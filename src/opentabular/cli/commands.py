"""Command line interface: `otab`."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from opentabular import __version__
from opentabular.engine import SUPPORTED_FUNCTIONS, CompileError, Query
from opentabular.model.tmdl import TmdlError
from opentabular.project import Project, ProjectError


def _load(path: str) -> Project:
    try:
        return Project.load(path)
    except (ProjectError, TmdlError) as e:
        raise click.ClickException(str(e)) from None


def _table(columns: list[str], rows: list[tuple]) -> str:
    def fmt(v) -> str:
        if v is None:
            return ""
        if isinstance(v, float):
            return f"{v:,.4f}".rstrip("0").rstrip(".")
        return str(v)

    cells = [[fmt(v) for v in r] for r in rows]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]
    numeric = [bool(rows) and all(isinstance(r[i], (int, float)) or r[i] is None for r in rows)
               for i in range(len(columns))]
    line = lambda vals: "  ".join(  # noqa: E731
        v.rjust(w) if num else v.ljust(w) for v, w, num in zip(vals, widths, numeric)
    ).rstrip()
    out = [line(columns), line(["-" * w for w in widths])]
    out += [line(r) for r in cells]
    return "\n".join(out)


project_option = click.option(
    "-p", "--project", "project_path", default=".", show_default=True, envvar="OTAB_PROJECT",
    help="Project folder (with opentabular.yml), or a TMDL folder. Also read from OTAB_PROJECT.",
)
query_options = [
    click.option("-m", "--measure", "measures", multiple=True,
                 help='Measure name, or an ad-hoc one as "Name = <DAX>". Repeatable.'),
    click.option("-g", "--group-by", "group_by", multiple=True, help="Column as Table[Column]. Repeatable."),
    click.option("-f", "--filter", "filters", multiple=True,
                 help="DAX condition on one column, e.g. \"Product[Color] = \\\"Red\\\"\". Repeatable."),
    click.option("-o", "--order-by", "order_by", multiple=True, help='Output column, optionally " desc".'),
    click.option("-n", "--limit", type=int, default=None, help="Maximum number of rows."),
    click.option("--role", "roles", multiple=True, help="Run as a viewer holding this security role. Repeatable."),
    click.option("--user", default=None, help="Viewer name, returned by USERNAME() in role filters."),
]


def _identity(roles, user):
    from opentabular.security import Identity

    return Identity(user, list(roles)) if roles or user else None


def _with_query_options(fn):
    for opt in reversed(query_options):
        fn = opt(fn)
    return fn


def _query(measures, group_by, filters, order_by, limit) -> Query:
    return Query(list(measures), list(group_by), list(filters), list(order_by), limit)


@click.group()
@click.version_option(__version__, prog_name="otab")
def main() -> None:
    """OpenTabular: a semantic layer on TMDL and DAX."""


@main.command()
@project_option
@click.option("--check-sources", is_flag=True, help="Also check bound columns against the database.")
@click.option("--strict", is_flag=True, help="Fail on unsupported DAX and warnings too.")
def validate(project_path: str, check_sources: bool, strict: bool) -> None:
    """Parse the model, compile every measure and report problems."""
    project = _load(project_path)
    try:
        issues = project.validate(check_sources=check_sources)
    except ProjectError as e:
        raise click.ClickException(str(e)) from None
    order = {"error": 0, "unsupported": 1, "warning": 2, "info": 3}
    for i in sorted(issues, key=lambda i: order[i.level]):
        click.echo(f"{i.level:<12}{i.where}: {i.message}")
    n_tables = len(project.model.tables)
    n_measures = len(project.model.all_measures())
    counts = {lvl: sum(1 for i in issues if i.level == lvl) for lvl in order}
    click.echo(
        f"{n_tables} tables, {n_measures} measures, {len(project.model.relationships)} relationships: "
        f"{counts['error']} errors, {counts['unsupported']} unsupported, "
        f"{counts['warning']} warnings, {counts['info']} notes"
    )
    failing = counts["error"] + (counts["unsupported"] + counts["warning"] if strict else 0)
    sys.exit(1 if failing else 0)


@main.command()
@project_option
@click.option("--json", "as_json", is_flag=True, help="Print the catalogue as JSON.")
def describe(project_path: str, as_json: bool) -> None:
    """Show the model catalogue: tables, columns, measures."""
    project = _load(project_path)
    info = project.describe()
    if as_json:
        click.echo(json.dumps(info, indent=2))
        return
    click.echo(f"Model: {info['model']}")
    click.echo("\nMeasures")
    for m in info["measures"]:
        desc = f"  {m['description']}" if m["description"] else ""
        click.echo(f"  [{m['name']}]{desc}")
    click.echo("\nTables")
    for t in info["tables"]:
        click.echo(f"  {t['name']}: " + ", ".join(c["name"] for c in t["columns"]))
    click.echo("\nRelationships")
    for r in info["relationships"]:
        click.echo(f"  {r['from']} -> {r['to']}" + ("" if r["active"] else "  (inactive)"))


@main.command()
@project_option
@_with_query_options
@click.option("--dialect", default="duckdb", show_default=True,
              help="Experimental: translate the SQL for another database (postgres, snowflake, "
                   "bigquery, databricks, redshift, clickhouse, mysql). Needs the 'dialects' extra.")
def sql(project_path, measures, group_by, filters, order_by, limit, roles, user, dialect) -> None:
    """Print the SQL a semantic query compiles to."""
    from opentabular.engine.transpile import DialectError, transpile

    project = _load(project_path)
    try:
        compiled = project.compile(_query(measures, group_by, filters, order_by, limit), True,
                                   _identity(roles, user))
        click.echo(transpile(compiled.sql, dialect))
    except (CompileError, DialectError) as e:
        raise click.ClickException(str(e)) from None


@main.command()
@click.argument("directory", default=".")
def init(directory: str) -> None:
    """Create a starter project: model, data, a metric test and an app."""
    from pathlib import Path

    from opentabular.scaffold import init_project

    try:
        written = init_project(Path(directory))
    except FileExistsError as e:
        raise click.ClickException(str(e)) from None
    for path in written:
        click.echo(f"created {path}")
    click.echo("Next: otab validate --check-sources, otab test, otab serve"
               + ("" if directory == "." else f"  (with -p {directory})"))


@main.group()
def agent() -> None:
    """Set up coding agents to work on this project."""


@agent.command("setup")
@project_option
def agent_setup_cmd(project_path: str) -> None:
    """Write AGENTS.md and agent skills for modelling and building apps."""
    from opentabular.scaffold import agent_setup

    project = _load(project_path)
    for path in agent_setup(project.root):
        click.echo(f"wrote {path}")


@main.command()
@project_option
@_with_query_options
@click.option("--json", "as_json", is_flag=True, help="Print rows as JSON.")
def query(project_path, measures, group_by, filters, order_by, limit, roles, user, as_json) -> None:
    """Run a semantic query and print the result."""
    project = _load(project_path)
    try:
        result = project.run(_query(measures, group_by, filters, order_by, limit), True,
                             _identity(roles, user))
    except (CompileError, ProjectError) as e:
        raise click.ClickException(str(e)) from None
    if as_json:
        click.echo(json.dumps(result.records(), indent=2, default=str))
    else:
        click.echo(_table(result.columns, result.rows))


@main.command()
@project_option
@click.argument("dax_query")
@click.option("--role", "roles", multiple=True, help="Run as a viewer holding this security role. Repeatable.")
@click.option("--user", default=None, help="Viewer name, returned by USERNAME() in role filters.")
@click.option("--sql", "show_sql", is_flag=True, help="Print the compiled SQL instead of running it.")
@click.option("--json", "as_json", is_flag=True, help="Print rows as JSON.")
def dax(project_path: str, dax_query: str, roles, user, show_sql: bool, as_json: bool) -> None:
    """Run a DAX query, for example: EVALUATE SUMMARIZECOLUMNS(T[Col], "Name", [Measure])."""
    project = _load(project_path)
    try:
        result = project.run_dax(dax_query, True, _identity(roles, user))
    except (CompileError, ProjectError) as e:
        raise click.ClickException(str(e)) from None
    if show_sql:
        click.echo(result.sql)
    elif as_json:
        click.echo(json.dumps(result.records(), indent=2, default=str))
    else:
        click.echo(_table(result.columns, result.rows))


@main.command()
@project_option
@click.argument("files", nargs=-1, type=click.Path(exists=True))
def test(project_path: str, files: tuple[str, ...]) -> None:
    """Run the project's metric tests (tests/*.yml)."""
    from pathlib import Path

    from opentabular.metric_tests import run_tests

    project = _load(project_path)
    try:
        outcomes = run_tests(project, [Path(f) for f in files] or None)
    except ProjectError as e:
        raise click.ClickException(str(e)) from None
    for o in outcomes:
        click.echo(f"{'PASS' if o.passed else 'FAIL'}  {o.name}" + (f"\n      {o.detail}" if o.detail else ""))
    failed = sum(1 for o in outcomes if not o.passed)
    click.echo(f"{len(outcomes) - failed} passed, {failed} failed")
    sys.exit(1 if failed or not outcomes else 0)


@main.command()
@project_option
@click.option("--role", "roles", multiple=True, help="Answer as a viewer holding this security role. Repeatable.")
@click.option("--user", default=None, help="Viewer name, returned by USERNAME() in role filters.")
def mcp(project_path: str, roles: tuple[str, ...], user: str | None) -> None:
    """Serve the model to AI clients over MCP (stdio)."""
    from opentabular.server.mcp import serve

    project = _load(project_path)
    try:
        serve(project, _identity(roles, user))
    except ProjectError as e:
        raise click.ClickException(str(e)) from None


@main.command()
@project_option
@click.option("--host", default="127.0.0.1", show_default=True, envvar="OTAB_HOST",
              help="Address to bind (or OTAB_HOST). Use 0.0.0.0 in a container.")
@click.option("--port", default=7979, show_default=True, envvar="PORT", help="Port (or the PORT variable).")
@click.option("--allow-adhoc", is_flag=True, help="Let pages send ad-hoc DAX measures (shown as 'ad hoc').")
@click.option("--user", default="otab", show_default=True, envvar="OTAB_USER", help="User name for sign-in.")
@click.option("--password", default=None, envvar="OTAB_PASSWORD",
              help="Require this shared password (HTTP Basic). Also read from OTAB_PASSWORD.")
@click.option("--role", "roles", multiple=True,
              help="Without sign-in: answer as a viewer holding this role, to preview it. Repeatable.")
@click.option("--access-log", is_flag=True, envvar="OTAB_ACCESS_LOG",
              help="Write one line per request: time, address, user, method, path, status, duration.")
@click.option("--trust-proxy", is_flag=True, envvar="OTAB_TRUST_PROXY",
              help="Behind a reverse proxy: take the caller's address and host from X-Forwarded-* headers.")
@click.option("--allowed-origin", "allowed_origins", multiple=True, envvar="OTAB_ALLOWED_ORIGINS",
              help="Another site allowed to send changes, e.g. https://intranet.example.com. Repeatable.")
def serve(project_path: str, host: str, port: int, allow_adhoc: bool, user: str, password: str | None,
          roles: tuple[str, ...], access_log: bool, trust_proxy: bool, allowed_origins: tuple[str, ...]) -> None:
    """Serve the explorer, dashboards, data page, data apps and the HTTP API."""
    import logging
    import signal
    import threading

    from opentabular.security import Identity, SecurityError
    from opentabular.server import make_server

    root = Path(project_path)
    if not (root / "opentabular.yml").exists() and (not root.exists() or not any(root.iterdir())):
        from opentabular.selfservice.ingest import ensure_project

        ensure_project(root)
        click.echo(f"Started an empty project in {root.resolve()}: open /data to add your files.")
    project = _load(project_path)
    has_users = bool((project.config.get("security") or {}).get("users"))
    if host not in ("127.0.0.1", "localhost", "::1") and not password and not has_users:
        raise click.ClickException(
            "refusing to listen on a public address without a password: set OTAB_PASSWORD, "
            "pass --password, or list security.users in opentabular.yml"
        )
    try:
        server = make_server(project_path, host, port, allow_adhoc, user, password,
                             Identity("preview", list(roles)) if roles else None,
                             access_log, trust_proxy, allowed_origins)
    except (ProjectError, TmdlError, SecurityError) as e:
        raise click.ClickException(str(e)) from None
    click.echo("Sign-in: " + ("personal accounts (otab user list)" if has_users
                              else f"user '{user}' with the shared password" if password
                              else "none (localhost only)"))
    click.echo(f"Explorer:  http://{host}:{port}/")
    click.echo(f"Data:      http://{host}:{port}/data")
    for app in server.holder.apps():
        click.echo(f"App:       http://{host}:{port}/apps/{app}")
    from opentabular.admin.history import settings as history_settings

    git = history_settings(project.config)
    if git["commit"]:
        click.echo("History:   each change made in the browser is committed to git"
                   + (" and pushed" if git["push"] else ""))
    click.echo("The model reloads when a .tmdl or .yml file changes. Ctrl+C to stop.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%Y-%m-%dT%H:%M:%S")
    # `docker stop` and systemd send SIGTERM: finish the requests in progress, then exit.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@main.command()
@project_option
@click.argument("measure")
@click.option("--json", "as_json", is_flag=True, help="Print as JSON.")
def lineage(project_path: str, measure: str, as_json: bool) -> None:
    """Show what a measure is built from and what depends on it."""
    project = _load(project_path)
    info = project.explain(measure)
    if info is None:
        raise click.ClickException(f"unknown measure {measure!r}")
    if as_json:
        click.echo(json.dumps(info, indent=2))
        return
    lin = info["lineage"]
    click.echo(f"[{info['name']}]  trust: {info['trust']}" + (f"  owner: {info['owner']}" if info["owner"] else ""))
    if info["description"]:
        click.echo(f"  {info['description']}")
    click.echo("\nDAX")
    for line in info["dax"].splitlines():
        click.echo(f"  {line}")
    click.echo("\nBuilt from measures: " + (", ".join(f"[{m}]" for m in lin["measures"]) or "none"))
    click.echo("Columns")
    for src in lin["sources"]:
        for col, physical in src["columns"].items():
            click.echo(f"  {col}  <-  {src['relation']}.{physical}")
    click.echo("Used by: " + (", ".join(f"[{m}]" for m in lin["used_by"]) or "none"))


@main.command()
@project_option
@click.argument("text")
def search(project_path: str, text: str) -> None:
    """Find measures and columns by name or description."""
    project = _load(project_path)
    hits = project.search(text)
    for h in hits:
        label = f"[{h['name']}]" if h["kind"] == "measure" else h["name"]
        click.echo(f"{h['kind']:<8} {label}" + (f"  {h['description']}" if h.get("description") else ""))
    if not hits:
        click.echo("no matches")


@main.command()
@click.argument("question", nargs=-1, required=True)
@project_option
@click.option("--no-ai", is_flag=True, help="Use the keyword reader even when an AI model is configured.")
@click.option("--role", "roles", multiple=True, help="Ask as a viewer holding this security role. Repeatable.")
@click.option("--user", default=None, help="Viewer name, returned by USERNAME() in role filters.")
@click.option("--json", "as_json", is_flag=True, help="Print the answer as JSON.")
def ask(question: tuple[str, ...], project_path: str, no_ai: bool, roles, user, as_json: bool) -> None:
    """Ask a question in plain language, e.g. otab ask top 5 products by sales in 2024"""
    from opentabular.selfservice.ask import AskError
    from opentabular.selfservice.ask import ask as run_ask

    project = _load(project_path)
    try:
        out = run_ask(project, " ".join(question), _identity(roles, user), use_ai=not no_ai)
    except (AskError, CompileError) as e:
        raise click.ClickException(str(e)) from None
    if as_json:
        click.echo(json.dumps(out, default=str, indent=2))
        return
    click.echo(f"Read as: {out['understood']}" + (f"  ({out['engine']})" if out["engine"] != "keywords" else ""))
    if out["explanation"]:
        click.echo(out["explanation"])
    for n in out["notes"]:
        click.echo(f"Note: {n}")
    click.echo("")
    click.echo(_table([c["name"] for c in out["columns"]], out["rows"]))


@main.command("add-data")
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@project_option
def add_data(files: tuple[str, ...], project_path: str) -> None:
    """Add CSV, Excel or Parquet files to a project (created if missing).

    Each file (each sheet of a workbook) becomes a table with starter
    measures; relationships and a calendar are found from the data."""
    from opentabular.selfservice.ingest import ImportError_, import_files

    try:
        result = import_files(project_path, list(files))
    except ImportError_ as e:
        raise click.ClickException(str(e)) from None
    for t in result.tables:
        key = f", key {t['key']}" if t["key"] else ""
        click.echo(f"table      '{t['name']}' from {t['file']}: {t['rows']:,} rows, {len(t['columns'])} columns{key}")
    for r in result.relationships:
        click.echo(f"relates    {r}")
    if result.calendar:
        click.echo(f"calendar   '{result.calendar}' covers the date columns")
    click.echo(f"measures   {', '.join(f'[{m}]' for m in result.measures)}")
    for n in result.notes:
        click.echo(f"note       {n}")
    click.echo(f"Next: otab serve -p {project_path}   (or edit the files in definition/)")


@main.group()
def user() -> None:
    """Manage the people who can sign in (security.users in opentabular.yml)."""


def _read_password(password_stdin: bool) -> str:
    if password_stdin:
        secret = sys.stdin.readline().rstrip("\n")
    else:
        secret = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if len(secret) < 8:
        raise click.ClickException("use a password of at least 8 characters")
    return secret


@user.command("add")
@click.argument("name")
@project_option
@click.option("--role", "roles", multiple=True, help="Security role from the model. Repeatable.")
@click.option("--editor", is_flag=True, help="May add data and change measures and dashboards.")
@click.option("--admin", is_flag=True, help="Sees every row and may change everything.")
@click.option("--email", default=None, help="Used as the author of the git commits of their changes.")
@click.option("--password-stdin", is_flag=True, help="Read the password from the first line of standard input.")
def user_add(name: str, project_path: str, roles, editor: bool, admin: bool, email: str | None,
             password_stdin: bool) -> None:
    """Add a person, or replace their settings and password."""
    from opentabular.admin.users import UserError, upsert_user
    from opentabular.security import hash_password

    project = _load(project_path)
    try:
        replaced = upsert_user(project, name, hash_password(_read_password(password_stdin)), list(roles),
                               editor, admin, email)
    except UserError as e:
        raise click.ClickException(str(e)) from None
    access = "admin" if admin else ", ".join(roles) or "no role (sees all rows)"
    click.echo(f"{'Updated' if replaced else 'Added'} {name}: {access}{', editor' if editor else ''}. "
               "A running server picks this up on the next request.")


@user.command("password")
@click.argument("name")
@project_option
@click.option("--password-stdin", is_flag=True, help="Read the password from the first line of standard input.")
def user_password(name: str, project_path: str, password_stdin: bool) -> None:
    """Set a new password for a person."""
    from opentabular.admin.users import UserError, set_password
    from opentabular.security import hash_password

    project = _load(project_path)
    try:
        set_password(project, name, hash_password(_read_password(password_stdin)))
    except UserError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"New password set for {name}.")


@user.command("remove")
@click.argument("name")
@project_option
def user_remove(name: str, project_path: str) -> None:
    """Remove a person."""
    from opentabular.admin.users import UserError, remove_user

    project = _load(project_path)
    try:
        remove_user(project, name)
    except UserError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"Removed {name}.")


@user.command("list")
@project_option
def user_list(project_path: str) -> None:
    """List the people who can sign in."""
    project = _load(project_path)
    rows = []
    for spec in (project.config.get("security") or {}).get("users") or []:
        rows.append((spec.get("name"), "yes" if spec.get("admin") else "", "yes" if spec.get("editor") else "",
                     ", ".join(spec.get("roles") or []), spec.get("email") or ""))
    if not rows:
        click.echo("No personal accounts. Add one with: otab user add <name> --role <role>")
        return
    click.echo(_table(["Name", "Admin", "Editor", "Roles", "Email"], rows))


@main.command("hash-password")
@click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
def hash_password_cmd(password: str) -> None:
    """Print a password hash for security.users in opentabular.yml."""
    from opentabular.security import hash_password

    click.echo(hash_password(password))


@main.command()
def functions() -> None:
    """List the DAX functions the compiler supports."""
    click.echo(", ".join(SUPPORTED_FUNCTIONS))


if __name__ == "__main__":
    main()
