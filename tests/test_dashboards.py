"""No-code dashboards: YAML specs, validation, running, and the HTTP API."""
import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from opentabular import Project
from opentabular.selfservice import dashboards as d

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "sales"
    shutil.copytree(ROOT / "examples" / "sales", root)
    return Project.load(root)


def test_example_dashboard_loads_and_compiles(project):
    found, errors = d.load_all(project.root)
    assert errors == [] and [x.slug for x in found] == ["sales-overview"]
    assert d.check(project, found[0]) == []
    assert [i for i in project.validate() if i.where == "dashboard"] == []


@pytest.mark.parametrize("spec,message", [
    ({"tiles": []}, "needs a title"),
    ({"title": "T", "tiles": [{"type": "pie", "measures": ["Orders"]}]}, "type must be one of"),
    ({"title": "T", "tiles": [{"type": "line", "measures": ["Orders"]}]}, "exactly one column"),
    ({"title": "T", "tiles": [{"type": "number", "measures": ["Orders"], "group_by": ["Product[Color]"]}]},
     "shows totals"),
    ({"title": "T", "tiles": [{"type": "bar", "group_by": ["Product[Color]"]}]}, "at least one measure"),
    ({"title": "T", "tiles": [{"type": "number", "measures": ["Orders"], "width": 7}]}, "from 1 to 4"),
    ({"title": "T", "tiles": [{"type": "table", "measures": "Orders", "limit": True}]}, "whole number"),
])
def test_malformed_specs_are_refused(spec, message):
    with pytest.raises(d.DashboardError, match=message):
        d.parse("x", spec)


def test_bad_names_are_refused():
    for slug in ("", "../x", "Upper", "a b"):
        with pytest.raises(d.DashboardError, match="lower-case"):
            d.parse(slug, {"title": "T"})


def test_saving_checks_every_tile_and_slicer(project):
    spec = {"title": "Mine", "filters": ["Product[Nope]"],
            "tiles": [{"type": "number", "measures": ["Orders"]}, {"type": "number", "measures": ["Nope"]}]}
    with pytest.raises(d.DashboardError) as e:
        d.save(project, "mine", spec)
    assert "tile 2" in str(e.value) and "filter Product[Nope]" in str(e.value)
    assert not (project.root / "dashboards" / "mine.yml").exists()
    spec["filters"], spec["tiles"] = ["Product[Color]"], spec["tiles"][:1]
    d.save(project, "mine", spec)
    with pytest.raises(d.DashboardError, match="already exists"):
        d.save(project, "mine", spec)
    d.save(project, "renamed", spec, original="mine")  # rename
    assert not (project.root / "dashboards" / "mine.yml").exists()
    assert d.load(project.root, "renamed").as_dict() == {"title": "Mine", "filters": ["Product[Color]"],
                                                        "tiles": [{"type": "number", "measures": ["Orders"]}]}
    # A broken file is reported by validate, not hidden.
    (project.root / "dashboards" / "broken.yml").write_text("title: [")
    assert any("broken.yml" in i.message for i in project.validate() if i.where == "dashboard")


def test_running_applies_the_page_filters_to_every_tile(project):
    dash = d.load(project.root, "sales-overview")
    tiles = d.run(project, dash, ['Product[Category] = "Bikes"', "'Date'[Year] = 2024"])
    by_title = {t.title: r for t, r in zip(dash.tiles, tiles)}
    assert by_title["Revenue by category"]["rows"] == [("Bikes", by_title["Revenue"]["rows"][0][0])]
    assert all(r["rows"][0][0].startswith("2024") for r in [by_title["Revenue by month"]])
    assert len(by_title["Top products"]["rows"]) <= 10
    assert d.values(project, "Product[Category]") == ["Accessories", "Bikes", "Clothing"]


def test_slicer_values_respect_row_level_security(project):
    from opentabular.security import Identity

    assert d.values(project, "Customer[Country]", Identity("v", ["Vietnam Sales"])) == ["Vietnam"]


# ---- HTTP ---------------------------------------------------------------------

@pytest.fixture()
def served(project):
    from opentabular.server import make_server

    server = make_server(project.root, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(url, body=None):
    req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            ctype = r.headers.get_content_type()
            raw = r.read()
            return r.status, json.loads(raw) if ctype == "application/json" else raw
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_dashboard_api(served):
    status, page = call(served + "/dashboards/sales-overview")
    assert status == 200 and b"Add a tile" in page
    assert call(served + "/dashboards")[0] == 200
    status, body = call(served + "/api/dashboards")
    assert body["dashboards"][0]["name"] == "sales-overview" and body["dashboards"][0]["tiles"] == 8
    status, body = call(served + "/api/dashboards/sales-overview")
    assert body["title"] == "Sales overview" and body["filters"][0] == "'Date'[Year]"
    status, body = call(served + "/api/dashboards/sales-overview/run", {"filters": ["'Date'[Year] = 2023"]})
    assert status == 200 and len(body["tiles"]) == 8 and body["tiles"][4]["rows"][0][0] == "2023-01"
    status, body = call(served + "/api/values?column=" + urllib.request.quote("'Date'[Year]"))
    assert body["values"] == [2023, 2024]
    spec = {"title": "Small", "tiles": [{"type": "number", "measures": ["Orders"]}]}
    assert call(served + "/api/dashboards/small", {"dashboard": spec})[1] == {"saved": "small"}
    status, body = call(served + "/api/dashboards/small", {"dashboard": {"title": "X", "tiles": [{"type": "number", "measures": ["No"]}]},
                                                             "original": "small"})
    assert status == 400 and "not saved" in body["error"]
    assert call(served + "/api/dashboards/small/delete", {})[1] == {"deleted": "small"}
    assert call(served + "/api/dashboards/small")[0] == 400
    assert call(served + "/api/dashboards/..%2Fopentabular/run", {})[0] == 400


def test_tile_layouts_are_read_written_and_checked(project):
    spec = {"title": "Laid out", "tiles": [
        {"type": "number", "measures": ["Orders"], "layout": {"x": 0, "y": 0, "w": 3, "h": 3}},
        {"type": "bar", "measures": ["Orders"], "group_by": ["Product[Color]"], "layout": {"x": 3, "y": 0, "w": 9, "h": 7},
         "width": 2},  # a layout wins over the older width
        {"type": "number", "measures": ["Customers"], "width": 1},
    ]}
    d.save(project, "laid-out", spec)
    tiles = d.load(project.root, "laid-out").as_dict()["tiles"]
    assert [t.get("layout") for t in tiles] == [{"x": 0, "y": 0, "w": 3, "h": 3}, {"x": 3, "y": 0, "w": 9, "h": 7}, None]
    assert "width" not in tiles[1] and tiles[2]["width"] == 1
    for layout, message in [
        ({"x": 0, "y": 0, "w": 6}, "needs x, y, w and h"),
        ({"x": 8, "y": 0, "w": 6, "h": 3}, "fit in 12 columns"),
        ({"x": 0, "y": 0, "w": 0, "h": 3}, "fit in 12 columns"),
        ({"x": 0, "y": 0, "w": 6, "h": 41}, "h from 1 to 40"),
        ({"x": 0, "y": -1, "w": 6, "h": 3}, "y must be from 0"),
        ({"x": 0.5, "y": 0, "w": 6, "h": 3}, "whole number"),
        ("big", "needs x, y, w and h"),
    ]:
        with pytest.raises(d.DashboardError, match=message):
            d.parse("x", {"title": "T", "tiles": [{"type": "number", "measures": ["Orders"], "layout": layout}]})
