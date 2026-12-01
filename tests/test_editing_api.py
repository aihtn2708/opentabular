"""Adding data and editing measures over HTTP, and who may do it."""
import base64
import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from opentabular import Project, Query
from opentabular.security import Identity, hash_password
from opentabular.server import make_server

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "examples" / "sales" / "data"


def _serve(project, **kw):
    server = make_server(project, port=0, **kw)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture()
def served(tmp_path):
    project = tmp_path / "sales"
    shutil.copytree(ROOT / "examples" / "sales", project)
    server, base = _serve(project)
    yield base, project
    server.shutdown()
    server.server_close()


def call(url, body=None, raw=None, auth=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(":".join(auth).encode()).decode())
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_data_page_and_summary(served):
    base, _ = served
    with urllib.request.urlopen(base + "/data") as r:
        assert r.status == 200 and b"Drop CSV, Excel or Parquet files here" in r.read()
    status, body = call(base + "/api/data")
    sales = next(t for t in body["tables"] if t["name"] == "Sales")
    assert status == 200 and sales["rows"] == 720 and sales["file"] == "data/sales.csv"
    assert any(m["name"] == "Total Sales" for m in sales["measures"])
    assert next(t for t in body["tables"] if t["name"] == "Time Intelligence")["kind"] == "calculation group"
    assert call(base + "/api/model")[1]["can_edit"] is True


def test_measure_round_trip(served):
    base, project = served
    status, body = call(base + "/api/measures/preview", {"expression": "[Orders] * 2"})
    orders = Project.load(project).run(Query(["Orders"])).rows[0][0]
    assert status == 200 and body["value"] == orders * 2
    status, body = call(base + "/api/measures", {"table": "Sales", "name": "Double Orders",
                                                  "expression": "[Orders] * 2", "description": "Twice the orders.",
                                                  "format": "#,##0", "folder": "Volume"})
    assert status == 200 and body == {"saved": "Double Orders", "table": "Sales"}
    status, body = call(base + "/api/query", {"measures": ["Double Orders"]})
    assert status == 200 and body["rows"] == [[orders * 2]]
    # Renamed, and moved to another table.
    status, body = call(base + "/api/measures", {"table": "Product", "name": "Orders x2",
                                                  "expression": "[Orders] * 2", "original": "Double Orders"})
    assert status == 200
    model = Project.load(project).model
    assert model.find_measure("Double Orders") is None
    assert "orders x2" in model.tables["product"].measures
    status, body = call(base + "/api/measures/delete", {"name": "Orders x2"})
    assert status == 200 and Project.load(project).model.find_measure("Orders x2") is None


def test_bad_measures_are_not_kept(served):
    base, project = served
    before = {f: f.read_text() for f in (project / "definition").rglob("*.tmdl")}
    cases = [
        ({"table": "Sales", "name": "X", "expression": "SUM(Sales[Nope])"}, "not saved"),
        ({"table": "Sales", "name": "X", "expression": "SUM(Sales[Quantity]"}, "not saved"),
        ({"table": "Sales", "name": "Total Sales", "expression": "1"}, "already exists"),
        ({"table": "Nope", "name": "X", "expression": "1"}, "unknown table"),
        ({"table": "Sales", "name": "Quantity", "expression": "1"}, "has a column named"),
        ({"table": "Sales", "name": "Total Sales", "expression": "1", "original": "Total Sales"}, None),
    ]
    for body, error in cases[:-1]:
        status, reply = call(base + "/api/measures", body)
        assert status == 400 and error in reply["error"], (body, reply)
    assert {f: f.read_text() for f in (project / "definition").rglob("*.tmdl")} == before
    # A measure others depend on can be neither renamed nor deleted.
    status, reply = call(base + "/api/measures", {"table": "Sales", "name": "Revenue",
                                                   "expression": "1", "original": "Total Sales"})
    assert status == 400 and "is used by" in reply["error"]
    status, reply = call(base + "/api/measures/delete", {"name": "Total Sales"})
    assert status == 400 and "is used by" in reply["error"]


def test_upload_adds_a_table_and_links_it(served, tmp_path):
    base, project = served
    csv = b"product_key,target\n1,100\n2,50\n3,25\n"
    status, body = call(base + "/api/data/upload?name=" + "targets%20(2024).csv", raw=csv)
    assert status == 200, body
    assert body["tables"][0]["name"] == "Targets (2024)"
    assert body["relationships"] == ["'Targets (2024)'[Product Key] -> 'Product'[Product Key]"]
    status, body = call(base + "/api/query", {"measures": ["Total Target"], "group_by": ["Product[Category]"]})
    assert status == 200 and sum(r[1] for r in body["rows"]) == 175
    status, body = call(base + "/api/data/upload?name=evil.sh", raw=b"rm -rf /")
    assert status == 400 and "unsupported file type" in body["error"]
    for raw in (b"\x00\x01", b'a"\x00,b\n1,2\n', b"\xff\xfe\x00x\n"):
        status, body = call(base + "/api/data/upload?name=broken.csv", raw=raw)
        assert status == 400 and not (project / "data" / "broken.csv").exists(), body
    status, body = call(base + "/api/data/upload?name=quoted.csv", raw=b'say "hi",n\nx,2\ny,3\n')
    assert status == 200 and [c["name"] for c in body["tables"][0]["columns"]] == ['Say "hi"', "N"]
    assert call(base + "/api/query", {"measures": ["Total N"]})[1]["rows"] == [[5]]


def test_only_editors_change_the_model(tmp_path):
    project = tmp_path / "sales"
    shutil.copytree(ROOT / "examples" / "sales", project)
    cfg = project / "opentabular.yml"
    cfg.write_text(cfg.read_text() + f"""
security:
  users:
    - name: viewer
      password_hash: {hash_password("v", 1000)}
      roles: [Vietnam Sales]
    - name: editor
      password_hash: {hash_password("e", 1000)}
      roles: [Vietnam Sales]
      editor: true
""")
    server, base = _serve(project)
    try:
        body = {"table": "Sales", "name": "X", "expression": "1"}
        for path in ("/api/measures", "/api/measures/preview", "/api/measures/delete"):
            assert call(base + path, body, auth=("viewer", "v"))[0] == 403
        assert call(base + "/api/data", auth=("viewer", "v"))[0] == 403
        assert call(base + "/api/data/upload?name=a.csv", raw=b"a\n1\n", auth=("viewer", "v"))[0] == 403
        assert call(base + "/api/model", auth=("viewer", "v"))[1]["can_edit"] is False
        assert call(base + "/api/measures", body, auth=("editor", "e"))[0] == 200
        assert call(base + "/api/measures", body)[0] == 401
    finally:
        server.shutdown()
        server.server_close()
    # A server previewing a role is read-only too.
    cfg.write_text(cfg.read_text().split("\nsecurity:")[0])
    server, base = _serve(project, preview=Identity("preview", ["Vietnam Sales"]))
    try:
        assert call(base + "/api/measures/delete", {"name": "X"})[0] == 403
    finally:
        server.shutdown()
        server.server_close()
