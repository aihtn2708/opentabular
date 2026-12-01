"""`otab serve`: a local HTTP server for people and data apps.

    GET  /                     metrics explorer (built in)
    GET  /sdk.js               the JavaScript client used by data apps
    GET  /static/base.css, /static/ui.js   shared by the built-in pages
    GET  /apps/<name>          a data app: <project>/apps/<name>.html
    GET  /api/model            catalogue: tables, columns, measures, apps
    POST /api/query            run a semantic query (JSON body)
    POST /api/dax              run DAX queries: {"queries": [{"query": "EVALUATE ..."}]}
    GET  /api/measures/<name>  definition, owner, trust level and lineage
    GET  /api/search?q=...     find measures and columns
    POST /api/ask              a question in plain language: {"question": "sales by category in 2024"}
    GET  /dashboards[/<name>]  no-code dashboards: view, filter, build (building: editors)
    GET  /api/dashboards       the dashboards in dashboards/*.yml
    GET  /api/dashboards/<n>   one dashboard's definition
    POST /api/dashboards/<n>/run   every tile's rows: {"filters": ["Product[Category] IN {"Bikes"}"]}
    POST /api/dashboards/<n>   save a dashboard: {"dashboard": {...}, "original": "<old name>"} (editors)
    POST /api/dashboards/<n>/delete  delete a dashboard (editors)
    GET  /api/values?column=Product[Category]   a column's values, for a slicer
    GET  /data                 add data and edit measures (editors)
    GET  /api/data             tables, files, row counts and measures (editors)
    POST /api/data/upload?name=sales.csv   add a CSV, Excel or Parquet file (editors)
    POST /api/measures         add or change a measure (editors)
    POST /api/measures/delete  delete a measure (editors)
    POST /api/measures/preview the total of a DAX expression, before saving (editors)

Pages never send SQL or DAX. They ask for measures by name, and the response
carries the SQL that ran and the trust level of each measure, so every number
on a page can show where it came from.

The model is reloaded when a .tmdl or .yml file changes.

Access (HTTP Basic on every route except /healthz):

Running it for a team (see SELF-HOSTING.md): put it behind a reverse proxy
that terminates HTTPS; `--access-log` writes one line per request; requests
that change data must come from the server's own pages (a browser sending
an Origin of another site is refused); repeated failed sign-ins from one
address are slowed down with 429 answers.


- `security.users` in opentabular.yml: each person signs in with their own
  name and password, and their roles decide which rows they see.
- a shared password (`--password` or OTAB_PASSWORD): one sign-in for everyone,
  with no row restriction. Meant for a test deployment.
- neither: no sign-in, localhost only. `--role` makes the server answer as a
  viewer holding that role, to preview what such a person sees.
"""
from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hmac
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from opentabular.admin import history
from opentabular.engine import CompileError
from opentabular.model.tmdl import TmdlError
from opentabular.project import Project, ProjectError
from opentabular.security import Identity, SecurityError, load_users
from opentabular.selfservice import ask as asking
from opentabular.selfservice import dashboards
from opentabular.selfservice.editing import (
    ChangeRefused,
    can_edit,
    data_summary,
    preview_measure,
    remove_measure,
    save_measure,
    save_upload,
)
from opentabular.server.api import MAX_ROWS, jsonable, run_dax, run_query
from opentabular.server.auth import SignInGuard
from opentabular.server.holder import ProjectHolder

# Files shared by the built-in pages.
_STATIC = {"base.css": "text/css; charset=utf-8", "ui.js": "text/javascript; charset=utf-8"}
_APP_NAME = re.compile(r"^[\w-]+$")


def _asset(name: str) -> bytes:
    return resources.files("opentabular.server").joinpath("web", name).read_bytes()


def make_handler(holder: ProjectHolder, allow_adhoc: bool, user: str = "otab", password: str | None = None,
                 preview: Identity | None = None, access_log: bool = False, trust_proxy: bool = False,
                 allowed_origins: tuple[str, ...] = ()):
    guard = SignInGuard()

    class Handler(BaseHTTPRequestHandler):
        server_version = "opentabular"
        sys_version = ""
        identity: Identity | None = None
        _started = 0.0

        def parse_request(self) -> bool:
            self._started = time.perf_counter()
            self.identity = None
            return super().parse_request()

        def log_message(self, fmt: str, *args) -> None:  # errors and requests go through log_request
            pass

        def log_request(self, code="-", size="-") -> None:
            if not access_log:
                return
            who = self.identity.name if self.identity and self.identity.name else "-"
            ms = (time.perf_counter() - self._started) * 1000 if self._started else 0
            path = urlparse(self.path).path if hasattr(self, "path") else "-"
            sys.stderr.write(f"{dt.datetime.now().isoformat(timespec='seconds')} {self.client()} {who} "
                             f"{getattr(self, 'command', '-')} {path} {code} {ms:.0f}ms\n")

        def client(self) -> str:
            """The caller's address; behind a trusted proxy, the address it reports."""
            if trust_proxy:
                forwarded = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
                if forwarded:
                    return forwarded
            return self.client_address[0]

        def _project_for_auth(self) -> Project:
            try:
                with holder.lock:
                    return holder.get()  # picks up users added to opentabular.yml
            except (ProjectError, TmdlError):
                return holder.project

        def _authorised(self) -> bool:
            """Check the sign-in and set `self.identity` for this request."""
            project = self._project_for_auth()
            users = load_users(project.config, project.model)
            if not users and not password:
                self.identity = preview
                return True
            address = self.client()
            if guard.blocked(address):
                self._json({"error": "too many failed sign-ins; try again in a few minutes"}, 429)
                return False
            scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
            name = secret = ""
            if scheme.lower() == "basic":
                with contextlib.suppress(ValueError, UnicodeDecodeError):
                    name, _, secret = base64.b64decode(token.strip()).decode().partition(":")
            for u in users:
                if u.name.casefold() == name.casefold() and guard.verify(name, secret, u.password_hash):
                    self.identity = Identity(u.name, u.roles, u.admin, u.editor)
                    return True
            if password and hmac.compare_digest(name.encode(), user.encode()) \
                    and hmac.compare_digest(secret.encode(), password.encode()):
                self.identity = Identity(name, admin=True)
                return True
            if name or secret:
                guard.failed(address)
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="OpenTabular", charset="UTF-8"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        # -- helpers -----------------------------------------------------
        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: Any, status: int = 200) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")

        def _guarded(self, fn, locked: bool = True) -> None:
            """Run `fn(project)` under the lock (or `fn()` managing the lock
            itself); turn failures into JSON errors."""
            try:
                if not locked:
                    return self._json(fn())
                with holder.lock:
                    self._json(fn(holder.get()))
            except CompileError as e:
                self._json({"error": str(e), "kind": type(e).__name__}, 400)
            except dashboards.DashboardError as e:
                self._json({"error": str(e), "kind": "dashboard"}, 400)
            except asking.AskError as e:
                self._json({"error": str(e), "kind": "ask"}, 400)
            except ChangeRefused as e:
                self._json({"error": str(e), "kind": "refused"}, 400)
            except (ProjectError, TmdlError, SecurityError) as e:
                self._json({"error": str(e), "kind": "model"}, 500)
            except (ValueError, TypeError, KeyError) as e:
                self._json({"error": f"bad request: {e}", "kind": "request"}, 400)

        # -- routes ------------------------------------------------------
        def do_GET(self) -> None:
            url = urlparse(self.path)
            path = unquote(url.path)
            if path == "/healthz":  # for the host's health check; reveals nothing
                return self._json({"ok": True})
            if not self._authorised():
                return
            if path in ("/", "/index.html"):
                return self._send(200, _asset("explorer.html"), "text/html; charset=utf-8")
            if path == "/dashboards" or (path.startswith("/dashboards/") and _APP_NAME.match(path[12:])):
                return self._send(200, _asset("dashboards.html"), "text/html; charset=utf-8")
            if path == "/api/dashboards":
                def listing(p: Project) -> dict:
                    found, errors = dashboards.load_all(p.root)
                    return {"dashboards": [{"name": d.slug, "title": d.title, "description": d.description,
                                            "tiles": len(d.tiles)} for d in found], "errors": errors}
                return self._guarded(listing)
            if path.startswith("/api/dashboards/"):
                slug = path[len("/api/dashboards/"):]
                return self._guarded(lambda p: {"name": slug, **dashboards.load(p.root, slug).as_dict()})
            if path == "/api/values":
                column = (parse_qs(url.query).get("column") or [""])[0]
                who = self.identity
                return self._guarded(lambda p: {"column": column, "values": [
                    jsonable(v) for v in dashboards.values(p, column, who)]})
            if path in ("/data", "/data/"):
                return self._send(200, _asset("data.html"), "text/html; charset=utf-8")
            if path == "/api/data":
                if not self._may_edit():
                    return
                return self._guarded(data_summary)
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path.startswith("/static/") and path[len("/static/"):] in _STATIC:
                name = path[len("/static/"):]
                return self._send(200, _asset(name), _STATIC[name])
            if path == "/sdk.js":
                return self._send(200, _asset("opentabular.js"), "text/javascript; charset=utf-8")
            if path == "/api/model":
                who = self.identity
                return self._guarded(lambda p: {
                    **p.describe(identity=who), "apps": holder.apps(), "allow_adhoc": allow_adhoc,
                    "viewer": None if who is None else {
                        "name": who.name, "roles": who.roles, "admin": who.admin},
                    "can_edit": can_edit(who), "ask": asking.status(p.config),
                })
            if path.startswith("/api/measures/"):
                name = path[len("/api/measures/"):]

                who = self.identity

                def explain(p: Project) -> dict:
                    info = p.explain(name, who)
                    if info is None:
                        raise CompileError(f"unknown measure {name!r}")
                    return info

                return self._guarded(explain)
            if path == "/api/search":
                text = (parse_qs(url.query).get("q") or [""])[0]
                who = self.identity
                return self._guarded(lambda p: {"results": p.search(text, identity=who)})
            if path.startswith("/apps/"):
                name = path[len("/apps/"):].removesuffix(".html").strip("/")
                file = holder.project.root / "apps" / f"{name}.html"
                if _APP_NAME.match(name) and file.is_file():
                    return self._send(200, file.read_bytes(), "text/html; charset=utf-8")
            self._json({"error": f"not found: {path}"}, 404)

        def _may_edit(self) -> bool:
            if can_edit(self.identity):
                return True
            self._json({"error": "you can view this model but not change it; ask its owner for editor access",
                        "kind": "forbidden"}, 403)
            return False

        def _edit(self, route: str, query: dict) -> None:
            if not self._may_edit():
                return
            root = holder.project.root
            length = int(self.headers.get("Content-Length") or 0)
            who = self.identity

            def recorded(change, message):
                def run(p: Project) -> dict:
                    out = change(p)
                    sha = history.record(root, p.config, who, message(out))
                    return {**out, "commit": sha} if sha else out
                return run

            if route == "/api/data/upload":
                name = (query.get("name") or [""])[0]
                return self._guarded(recorded(
                    lambda p: save_upload(root, name, self.rfile, length),
                    lambda out: f"Add data from {Path(name).name}: " + ", ".join(t["name"] for t in out["tables"])))
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as e:
                return self._json({"error": f"bad request: {e}", "kind": "request"}, 400)
            if route == "/api/measures":
                verb = "Change" if body.get("original") else "Add"
                return self._guarded(recorded(lambda p: save_measure(root, body),
                                              lambda out: f"{verb} measure [{out['saved']}]"))
            if route == "/api/measures/delete":
                return self._guarded(recorded(
                    lambda p: remove_measure(root, str(body.get("name") or ""), bool(body.get("force"))),
                    lambda out: f"Delete measure [{out['deleted']}]"))
            return self._guarded(lambda p: preview_measure(p, str(body.get("expression") or ""), who))

        def _dashboard(self, rest: str) -> None:
            slug, _, action = rest.partition("/")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as e:
                return self._json({"error": f"bad request: {e}", "kind": "request"}, 400)
            who = self.identity
            if action == "run":
                filters = body.get("filters") or []
                if not isinstance(filters, list) or not all(isinstance(f, str) for f in filters):
                    return self._json({"error": "bad request: filters must be a list of strings"}, 400)

                def run(p: Project) -> dict:
                    tiles = dashboards.run(p, dashboards.load(p.root, slug), filters, who, MAX_ROWS)
                    for t in tiles:
                        if "rows" in t:
                            t["rows"] = [[jsonable(v) for v in r] for r in t["rows"]]
                    return {"tiles": tiles}
                return self._guarded(run)
            if not self._may_edit():
                return
            def committed(out: dict, p: Project, message: str) -> dict:
                sha = history.record(p.root, p.config, who, message)
                return {**out, "commit": sha} if sha else out

            if action == "delete":
                def delete(p: Project) -> dict:
                    dashboards.delete(p.root, slug)
                    return committed({"deleted": slug}, p, f"Delete dashboard {slug}")
                return self._guarded(delete)
            if action:
                return self._json({"error": "not found"}, 404)
            spec, original = body.get("dashboard"), body.get("original")
            verb = "Change" if original else "Add"
            return self._guarded(lambda p: committed(
                {"saved": dashboards.save(p, slug, spec, original).slug}, p, f"{verb} dashboard {slug}"))

        def _same_origin(self) -> bool:
            """Browsers send Origin with a POST: refuse one from another site,
            so a page elsewhere cannot use a signed-in person's session."""
            origin = self.headers.get("Origin")
            if origin and origin in allowed_origins:
                return True
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                return False
            if not origin:
                return True  # not sent by a browser, or an older browser on the same site
            host = self.headers.get("X-Forwarded-Host") if trust_proxy and self.headers.get("X-Forwarded-Host") \
                else self.headers.get("Host")
            return urlparse(origin).netloc.casefold() == (host or "").casefold()

        def do_POST(self) -> None:
            if not self._same_origin():
                return self._json({"error": "requests from another site are refused", "kind": "forbidden"}, 403)
            if not self._authorised():
                return
            url = urlparse(self.path)
            route = url.path
            if route.startswith("/api/dashboards/"):
                return self._dashboard(route[len("/api/dashboards/"):])
            if route in ("/api/data/upload", "/api/measures", "/api/measures/delete", "/api/measures/preview"):
                return self._edit(route, parse_qs(url.query))
            if route not in ("/api/query", "/api/dax", "/api/ask"):
                return self._json({"error": "not found"}, 404)
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as e:
                return self._json({"error": f"bad request: {e}", "kind": "request"}, 400)
            who = self.identity
            if route == "/api/ask":
                def answer() -> dict:
                    with holder.lock:
                        p = holder.get()
                        cat = asking.catalogue(p, who)
                    # The AI may take a while: other requests go on meanwhile.
                    text, plan = asking.plan_question(p, str(body.get("question") or ""), who, cat=cat)
                    with holder.lock:
                        out = asking.answer(p, text, plan, who, MAX_ROWS)
                    out["rows"] = [[jsonable(v) for v in r] for r in out["rows"]]
                    return out
                return self._guarded(answer, locked=False)
            handler = run_dax if route == "/api/dax" else run_query
            self._guarded(lambda p: handler(p, body, allow_adhoc, who))

    return Handler


def make_server(project_path: str | Path, host: str = "127.0.0.1", port: int = 7979,
                allow_adhoc: bool = False, user: str = "otab", password: str | None = None,
                preview: Identity | None = None, access_log: bool = False, trust_proxy: bool = False,
                allowed_origins: tuple[str, ...] = ()) -> Server:
    holder = ProjectHolder(project_path)
    holder.project.connect()
    load_users(holder.project.config, holder.project.model)  # fail early on a bad user list
    server = Server(
        (host, port), make_handler(holder, allow_adhoc, user, password, preview, access_log, trust_proxy,
                                   tuple(allowed_origins)))
    server.holder = holder
    return server


class Server(ThreadingHTTPServer):
    """The HTTP server, with the project it serves."""

    daemon_threads = True
    holder: ProjectHolder
