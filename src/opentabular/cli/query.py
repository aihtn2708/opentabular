"""Commands that run queries: query, sql, dax, ask, test."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from opentabular.cli.base import (
    build_query,
    identity_from,
    load_project,
    main,
    print_table,
    project_option,
    with_query_options,
)
from opentabular.engine import CompileError
from opentabular.project import ProjectError


@main.command()
@project_option
@with_query_options
@click.option("--dialect", default="duckdb", show_default=True,
              help="Experimental: translate the SQL for another database (postgres, snowflake, "
                   "bigquery, databricks, redshift, clickhouse, mysql). Needs the 'dialects' extra.")
def sql(project_path, measures, group_by, filters, order_by, limit, roles, user, dialect) -> None:
    """Print the SQL a semantic query compiles to."""
    from opentabular.engine.transpile import DialectError, transpile

    project = load_project(project_path)
    try:
        compiled = project.compile(build_query(measures, group_by, filters, order_by, limit), True,
                                   identity_from(roles, user))
        click.echo(transpile(compiled.sql, dialect))
    except (CompileError, DialectError) as e:
        raise click.ClickException(str(e)) from None


@main.command()
@project_option
@with_query_options
@click.option("--json", "as_json", is_flag=True, help="Print rows as JSON.")
def query(project_path, measures, group_by, filters, order_by, limit, roles, user, as_json) -> None:
    """Run a semantic query and print the result."""
    project = load_project(project_path)
    try:
        result = project.run(build_query(measures, group_by, filters, order_by, limit), True,
                             identity_from(roles, user))
    except (CompileError, ProjectError) as e:
        raise click.ClickException(str(e)) from None
    if as_json:
        click.echo(json.dumps(result.records(), indent=2, default=str))
    else:
        click.echo(print_table(result.columns, result.rows))


@main.command()
@project_option
@click.argument("dax_query")
@click.option("--role", "roles", multiple=True, help="Run as a viewer holding this security role. Repeatable.")
@click.option("--user", default=None, help="Viewer name, returned by USERNAME() in role filters.")
@click.option("--sql", "show_sql", is_flag=True, help="Print the compiled SQL instead of running it.")
@click.option("--json", "as_json", is_flag=True, help="Print rows as JSON.")
def dax(project_path: str, dax_query: str, roles, user, show_sql: bool, as_json: bool) -> None:
    """Run a DAX query, for example: EVALUATE SUMMARIZECOLUMNS(T[Col], "Name", [Measure])."""
    project = load_project(project_path)
    try:
        result = project.run_dax(dax_query, True, identity_from(roles, user))
    except (CompileError, ProjectError) as e:
        raise click.ClickException(str(e)) from None
    if show_sql:
        click.echo(result.sql)
    elif as_json:
        click.echo(json.dumps(result.records(), indent=2, default=str))
    else:
        click.echo(print_table(result.columns, result.rows))


@main.command()
@project_option
@click.argument("files", nargs=-1, type=click.Path(exists=True))
def test(project_path: str, files: tuple[str, ...]) -> None:
    """Run the project's metric tests (tests/*.yml)."""

    from opentabular.metric_tests import run_tests

    project = load_project(project_path)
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

    project = load_project(project_path)
    try:
        out = run_ask(project, " ".join(question), identity_from(roles, user), use_ai=not no_ai)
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
    click.echo(print_table([c["name"] for c in out["columns"]], out["rows"]))
