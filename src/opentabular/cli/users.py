"""otab user ... and otab hash-password: the people who can sign in."""
from __future__ import annotations

import sys

import click

from opentabular.cli.base import load_project, main, print_table, project_option


@main.group()
def user() -> None:
    """Manage the people who can sign in (kept in users.yml)."""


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

    project = load_project(project_path)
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

    project = load_project(project_path)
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

    project = load_project(project_path)
    try:
        remove_user(project, name)
    except UserError as e:
        raise click.ClickException(str(e)) from None
    click.echo(f"Removed {name}.")


@user.command("list")
@project_option
def user_list(project_path: str) -> None:
    """List the people who can sign in."""
    project = load_project(project_path)
    rows = []
    for spec in (project.config.get("security") or {}).get("users") or []:
        rows.append((spec.get("name"), "yes" if spec.get("admin") else "", "yes" if spec.get("editor") else "",
                     ", ".join(spec.get("roles") or []), spec.get("email") or ""))
    if not rows:
        click.echo("No personal accounts. Add one with: otab user add <name> --role <role>")
        return
    click.echo(print_table(["Name", "Admin", "Editor", "Roles", "Email"], rows))


@main.command("hash-password")
@click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
def hash_password_cmd(password: str) -> None:
    """Print a password hash for security.users in opentabular.yml."""
    from opentabular.security import hash_password

    click.echo(hash_password(password))
