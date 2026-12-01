"""Commands about the model: init, validate, describe, search, lineage, functions, agent setup."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from opentabular.cli.base import load_project, main, project_option
from opentabular.engine import SUPPORTED_FUNCTIONS
from opentabular.project import ProjectError


@main.command()
@project_option
@click.option("--check-sources", is_flag=True, help="Also check bound columns against the database.")
@click.option("--strict", is_flag=True, help="Fail on unsupported DAX and warnings too.")
def validate(project_path: str, check_sources: bool, strict: bool) -> None:
    """Parse the model, compile every measure and report problems."""
    project = load_project(project_path)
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
    project = load_project(project_path)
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
@click.argument("directory", default=".")
def init(directory: str) -> None:
    """Create a starter project: model, data, a metric test and an app."""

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

    project = load_project(project_path)
    for path in agent_setup(project.root):
        click.echo(f"wrote {path}")


@main.command()
@project_option
@click.argument("measure")
@click.option("--json", "as_json", is_flag=True, help="Print as JSON.")
def lineage(project_path: str, measure: str, as_json: bool) -> None:
    """Show what a measure is built from and what depends on it."""
    project = load_project(project_path)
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
    project = load_project(project_path)
    hits = project.search(text)
    for h in hits:
        label = f"[{h['name']}]" if h["kind"] == "measure" else h["name"]
        click.echo(f"{h['kind']:<8} {label}" + (f"  {h['description']}" if h.get("description") else ""))
    if not hits:
        click.echo("no matches")


@main.command()
def functions() -> None:
    """List the DAX functions the compiler supports."""
    click.echo(", ".join(SUPPORTED_FUNCTIONS))
