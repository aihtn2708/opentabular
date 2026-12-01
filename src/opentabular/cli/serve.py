"""Commands that serve the model: serve (HTTP) and mcp."""
from __future__ import annotations

from pathlib import Path

import click

from opentabular.cli.base import identity_from, load_project, main, project_option
from opentabular.model.tmdl import TmdlError
from opentabular.project import ProjectError


@main.command()
@project_option
@click.option("--role", "roles", multiple=True, help="Answer as a viewer holding this security role. Repeatable.")
@click.option("--user", default=None, help="Viewer name, returned by USERNAME() in role filters.")
def mcp(project_path: str, roles: tuple[str, ...], user: str | None) -> None:
    """Serve the model to AI clients over MCP (stdio)."""
    from opentabular.server.mcp import serve

    project = load_project(project_path)
    try:
        serve(project, identity_from(roles, user))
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
    project = load_project(project_path)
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
