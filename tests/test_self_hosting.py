"""What a long-running, shared server needs: sign-in speed and limits, origin
checks, request logs, user management and git history of browser changes."""
import base64
import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

from opentabular import Project
from opentabular.security import hash_password
from opentabular.server import SignInGuard, make_server
from opentabular.admin.users import UserError, remove_user, set_password, upsert_user

ROOT = Path(__file__).resolve().parents[1]


def call(url, body=None, auth=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **(headers or {})})
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(":".join(auth).encode()).decode())
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}"), r.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), e.headers


@pytest.fixture()
def project(tmp_path):
    root = tmp_path / "sales"
    shutil.copytree(ROOT / "examples" / "sales", root)
    return root


def serve(root, **kw):
    server = make_server(root, port=0, **kw)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_users_are_kept_in_their_own_file_out_of_git(project):
    cfg = project / "opentabular.yml"
    before = cfg.read_text()
    p = Project.load(project)
    assert upsert_user(p, "lan", hash_password("pw-lan-123", 1000), ["Vietnam Sales"], editor=True,
                       email="lan@example.com") is False
    assert upsert_user(Project.load(project), "boss", hash_password("pw-boss-123", 1000), [], admin=True) is False
    assert upsert_user(Project.load(project), "LAN", hash_password("pw-lan-456", 1000), ["Vietnam Sales"]) is True
    text = cfg.read_text()
    assert text.startswith(before.rstrip()) and yaml.safe_load(text)["security"] == {"users_file": "users.yml"}
    users_file = project / "users.yml"
    assert oct(users_file.stat().st_mode & 0o777) == "0o600"
    assert (project / ".gitignore").read_text().splitlines()[-1] == "users.yml"
    users = Project.load(project).config["security"]["users"]
    assert [(u["name"], u.get("editor"), u.get("admin")) for u in users] == [("LAN", None, None), ("boss", None, True)]
    set_password(Project.load(project), "boss", "pbkdf2_sha256$1$x$y")
    remove_user(Project.load(project), "lan")
    assert [u["name"] for u in yaml.safe_load(users_file.read_text())["users"]] == ["boss"]
    with pytest.raises(UserError, match="no role named"):
        upsert_user(Project.load(project), "x", "h", ["Nope"])
    with pytest.raises(UserError, match="cannot"):
        upsert_user(Project.load(project), "a:b", "h", [])
    with pytest.raises(UserError, match="no user named"):
        remove_user(Project.load(project), "ghost")


def test_users_listed_inline_stay_inline(project):
    cfg = project / "opentabular.yml"
    head = cfg.read_text()
    cfg.write_text(head + f"""
security:
  users:
  - name: old
    password_hash: {hash_password("pw-old-123", 1000)}
""")
    upsert_user(Project.load(project), "new", hash_password("pw-new-123", 1000), [])
    assert cfg.read_text().startswith(head.rstrip())
    assert [u["name"] for u in yaml.safe_load(cfg.read_text())["security"]["users"]] == ["old", "new"]
    assert not (project / "users.yml").exists()
    cfg.write_text(cfg.read_text() + "  users_file: users.yml\n")
    from opentabular.project import ProjectError
    with pytest.raises(ProjectError, match="not both"):
        Project.load(project)


def test_new_users_work_without_a_restart_and_sign_ins_are_cached(project):
    server, base = serve(project)
    try:
        assert call(base + "/api/model")[0] == 200  # no users yet: open on localhost
        upsert_user(Project.load(project), "lan", hash_password("pw-lan-123"), ["Vietnam Sales"])
        assert call(base + "/api/model")[0] == 401
        started = time.perf_counter()
        assert call(base + "/api/model", auth=("lan", "pw-lan-123"))[0] == 200
        first = time.perf_counter() - started
        started = time.perf_counter()
        for _ in range(3):
            assert call(base + "/api/model", auth=("lan", "pw-lan-123"))[0] == 200
        assert (time.perf_counter() - started) / 3 < first  # the slow hash ran once
        assert call(base + "/api/model", auth=("lan", "wrong"))[0] == 401
    finally:
        server.shutdown()
        server.server_close()


def test_repeated_failures_are_slowed_down():
    guard = SignInGuard()
    for _ in range(SignInGuard.MAX_FAILURES - 1):
        guard.failed("10.0.0.1")
    assert not guard.blocked("10.0.0.1")
    guard.failed("10.0.0.1")
    assert guard.blocked("10.0.0.1") and not guard.blocked("10.0.0.2")


def test_failed_sign_ins_get_429_from_one_address_only(project):
    server, base = serve(project, password="right-password-1", trust_proxy=True)
    try:
        for _ in range(SignInGuard.MAX_FAILURES):
            assert call(base + "/api/model", auth=("otab", "nope"), headers={"X-Forwarded-For": "203.0.113.9"})[0] == 401
        assert call(base + "/api/model", auth=("otab", "right-password-1"),
                    headers={"X-Forwarded-For": "203.0.113.9"})[0] == 429
        assert call(base + "/api/model", auth=("otab", "right-password-1"),
                    headers={"X-Forwarded-For": "198.51.100.7"})[0] == 200
    finally:
        server.shutdown()
        server.server_close()


def test_changes_from_another_site_are_refused(project):
    server, base = serve(project, allowed_origins=("https://intranet.example.com",))
    host = base.removeprefix("http://")
    body = {"table": "Sales", "name": "X", "expression": "1"}
    try:
        status, reply, headers = call(base + "/api/measures/preview", {"expression": "1"},
                                      headers={"Origin": "https://evil.example"})
        assert status == 403 and "another site" in reply["error"]
        assert call(base + "/api/measures", body, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
        assert call(base + "/api/measures/preview", {"expression": "1"}, headers={"Origin": f"http://{host}"})[0] == 200
        assert call(base + "/api/measures/preview", {"expression": "1"},
                    headers={"Origin": "https://intranet.example.com", "Sec-Fetch-Site": "cross-site"})[0] == 200
        assert call(base + "/api/measures/preview", {"expression": "1"})[0] == 200  # scripts send no Origin
        assert headers["X-Content-Type-Options"] == "nosniff" and headers["X-Frame-Options"] == "SAMEORIGIN"
    finally:
        server.shutdown()
        server.server_close()


def test_access_log(project, capfd):
    server, base = serve(project, access_log=True, password="right-password-1")
    try:
        call(base + "/api/model", auth=("otab", "right-password-1"))
        call(base + "/healthz")
    finally:
        server.shutdown()
        server.server_close()
    lines = [ln for ln in capfd.readouterr().err.splitlines() if " GET " in ln]
    assert any(" 127.0.0.1 otab GET /api/model 200 " in ln for ln in lines)
    assert any(" 127.0.0.1 - GET /healthz 200 " in ln for ln in lines)
    assert not any("right-password" in ln for ln in lines)


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_browser_changes_are_committed_with_their_author(project, monkeypatch):
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
    cfg = project / "opentabular.yml"
    cfg.write_text(cfg.read_text() + "\ngit:\n  commit: true\n")
    upsert_user(Project.load(project), "lan", hash_password("pw-lan-123", 1000), [], editor=True,
                email="lan@example.com")
    _git(project, "add", "-A")
    _git(project, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "users")
    monkeypatch.delenv("OTAB_GIT_COMMIT", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(project / ".no-global-gitconfig"))  # as on a fresh server
    server, base = serve(project)
    who = ("lan", "pw-lan-123")
    try:
        status, out, _ = call(base + "/api/measures", {"table": "Sales", "name": "Twice Orders",
                                                         "expression": "[Orders] * 2"}, auth=who)
        assert status == 200 and out["commit"]
        status, out, _ = call(base + "/api/data/upload?name=targets.csv", raw=b"product_key,target\n1,5\n",
                              auth=who, headers={"Content-Type": "text/csv"})
        assert status == 200 and out["commit"]
        spec = {"title": "Mine", "tiles": [{"type": "number", "measures": ["Twice Orders"]}]}
        assert call(base + "/api/dashboards/mine", {"dashboard": spec}, auth=who)[1]["commit"]
        assert call(base + "/api/measures/preview", {"expression": "1"}, auth=who)[1].get("commit") is None
        status, out, _ = call(base + "/api/measures", {"table": "Sales", "name": "Bad", "expression": "SUM(x[y])"},
                              auth=who)
        assert status == 400  # refused changes make no commit
    finally:
        server.shutdown()
        server.server_close()
    log = _git(project, "log", "--format=%an <%ae>|%cn|%s", "-4").splitlines()
    assert "users.yml" not in _git(project, "ls-files")  # password hashes stay out of git
    assert log == [
        "lan <lan@example.com>|OpenTabular server|Add dashboard mine",
        "lan <lan@example.com>|OpenTabular server|Add data from targets.csv: Targets",
        "lan <lan@example.com>|OpenTabular server|Add measure [Twice Orders]",
        "t <t@t>|t|users",
    ]
    assert _git(project, "status", "--porcelain") == ""
