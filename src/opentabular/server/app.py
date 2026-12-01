"""`otab serve`: a local HTTP server for people and data apps.

    GET  /                     metrics explorer (built in)
    GET  /sdk.js               the JavaScript client used by data apps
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
    POST /api/dashboards/<n>/run   every tile's rows: {"filters": ["Product[Category] IN {\"Bikes\"}"]}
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
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from opentabular.admin import history
from opentabular.engine import CompileError, Query
from opentabular.model.tmdl import TmdlError
from opentabular.project import Project, ProjectError
from opentabular.security import Identity, SecurityError, load_users, verify_password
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

MAX_ROWS = 5000
_APP_NAME = re.compile(r"^[\w-]+$")


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    return v


def _asset(name: str) -> bytes:
    return resources.files("opentabular.server").joinpath("web", name).read_bytes()


class ProjectHolder:
    """Holds the loaded project and reloads it when its files change."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.project = Project.load(self.path)
        self.signature = self._signature()

    def _signature(self) -> tuple:
        root = self.project.root
        files = list(root.rglob("*.tmdl")) + list(root.glob("*.yml")) + list(root.glob("*.yaml"))
        return tuple(sorted((str(f), f.stat().st_mtime_ns) for f in files if f.is_file()))

    def get(self) -> Project:
        """Call with the lock held."""
        sig = self._signature()
        if sig != self.signature:
            self.project = Project.load(self.path)  # raises if the edit broke the model
            self.signature = sig
        return self.project

    def apps(self) -> list[str]:
        folder = self.project.root / "apps"
        return sorted(p.stem for p in folder.glob("*.html")) if folder.is_dir() else []


def run_query(project: Project, body: dict, allow_adhoc: bool, identity: Identity | None = None) -> dict:
    def pick(*names: str, default=None):
        for n in names:
            if n in body and body[n] is not None:
                return body[n]
        return default

    limit = pick("limit")
    limit = MAX_ROWS if limit is None else max(0, min(int(limit), MAX_ROWS))
    q = Query(
        measures=list(pick("measures", default=[])),
        group_by=list(pick("group_by", "groupBy", default=[])),
        filters=list(pick("filters", default=[])),
        order_by=list(pick("order_by", "orderBy", default=[])),
        limit=limit + 1,
    )
    started = time.perf_counter()
    result = project.run(q, allow_adhoc_measures=allow_adhoc, identity=identity)
    return {
        "columns": [
            {"name": c.name, "kind": c.kind, "format": c.format_string, "source": c.source,
             "trust": c.trust, "owner": c.owner}
            for c in result.meta
        ],
        "rows": [[_jsonable(v) for v in r] for r in result.rows[:limit]],
        "truncated": len(result.rows) > limit,
        "sql": result.sql,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


def run_dax(project: Project, body: dict, allow_adhoc: bool, identity: Identity | None = None) -> dict:
    """Answer in the shape of Power BI's executeQueries REST API, so a client
    written for that API can be pointed here. Only the DAX query shapes listed
    in opentabular.dax.query are accepted."""
    queries = body.get("queries")
    if queries is None and "query" in body:
        queries = [{"query": body["query"]}]
    if not isinstance(queries, list) or not queries:
        raise ValueError('expected {"queries": [{"query": "EVALUATE ..."}]}')
    results = []
    for item in queries:
        result = project.run_dax(str(item["query"]), allow_adhoc, identity)
        rows = [dict(zip(result.columns, (_jsonable(v) for v in r))) for r in result.rows[:MAX_ROWS]]
        results.append({"tables": [{"rows": rows}], "sql": result.sql})
    return {"results": results}


class SignInGuard:
    """Remembers good sign-ins for a while, so the slow password hash runs
    once per person rather than once per request, and slows down addresses
    that keep failing."""

    TTL = 600  # seconds a verified password is remembered
    WINDOW, MAX_FAILURES, BLOCK = 300, 10, 300

    def __init__(self) -> None:
        self._key = os.urandom(32)
        self._good: dict[bytes, float] = {}
        self._failures: dict[str, list[float]] = {}
        self._blocked: dict[str, float] = {}
        self._lock = threading.Lock()

    def _token(self, name: str, secret: str, stored: str) -> bytes:
        return hmac.new(self._key, f"{name}\0{secret}\0{stored}".encode(), hashlib.sha256).digest()

    def verify(self, name: str, secret: str, stored: str) -> bool:
        token, now = self._token(name, secret, stored), time.monotonic()
        with self._lock:
            if self._good.get(token, 0) > now:
                return True
        if not verify_password(secret, stored):
            return False
        with self._lock:
            if len(self._good) > 10_000:
                self._good.clear()
            self._good[token] = now + self.TTL
        return True

    def blocked(self, address: str) -> bool:
        with self._lock:
            until = self._blocked.get(address)
            if until and until > time.monotonic():
                return True
            self._blocked.pop(address, None)
            return False

    def failed(self, address: str) -> None:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(address, []) if t > now - self.WINDOW] + [now]
            self._failures[address] = recent
            if len(recent) >= self.MAX_FAILURES:
                self._blocked[address] = now + self.BLOCK
                self._failures.pop(address, None)
            if len(self._failures) > 10_000:
                self._failures.clear()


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
                try:
                    name, _, secret = base64.b64decode(token.strip()).decode().partition(":")
                except (ValueError, UnicodeDecodeError):
                    pass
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
        def do_GET(self) -> None:  # noqa: N802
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
                    _jsonable(v) for v in dashboards.values(p, column, who)]})
            if path in ("/data", "/data/"):
                return self._send(200, _asset("data.html"), "text/html; charset=utf-8")
            if path == "/api/data":
                if not self._may_edit():
                    return
                return self._guarded(data_summary)
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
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
                            t["rows"] = [[_jsonable(v) for v in r] for r in t["rows"]]
                    return {"tiles": tiles}
                return self._guarded(run)
            if not self._may_edit():
                return
            def committed(out: dict, p: Project, message: str) -> dict:
                sha = history.record(p.root, p.config, who, message)
                return {**out, "commit": sha} if sha else out

            if action == "delete":
                return self._guarded(lambda p: committed(
                    (dashboards.delete(p.root, slug), {"deleted": slug})[1], p, f"Delete dashboard {slug}"))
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

        def do_POST(self) -> None:  # noqa: N802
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
                    out["rows"] = [[_jsonable(v) for v in r] for r in out["rows"]]
                    return out
                return self._guarded(answer, locked=False)
            handler = run_dax if route == "/api/dax" else run_query
            self._guarded(lambda p: handler(p, body, allow_adhoc, who))

    return Handler


def make_server(project_path: str | Path, host: str = "127.0.0.1", port: int = 7979,
                allow_adhoc: bool = False, user: str = "otab", password: str | None = None,
                preview: Identity | None = None, access_log: bool = False, trust_proxy: bool = False,
                allowed_origins: tuple[str, ...] = ()) -> ThreadingHTTPServer:
    holder = ProjectHolder(project_path)
    holder.project.connect()
    load_users(holder.project.config, holder.project.model)  # fail early on a bad user list
    server = ThreadingHTTPServer(
        (host, port), make_handler(holder, allow_adhoc, user, password, preview, access_log, trust_proxy,
                                   tuple(allowed_origins)))
    server.daemon_threads = True
    server.holder = holder  # type: ignore[attr-defined]
    return server
