"""The `otab` command group and helpers shared by its commands."""
from __future__ import annotations

import click

from opentabular import __version__
from opentabular.engine import Query
from opentabular.model.tmdl import TmdlError
from opentabular.project import Project, ProjectError


def load_project(path: str) -> Project:
    try:
        return Project.load(path)
    except (ProjectError, TmdlError) as e:
        raise click.ClickException(str(e)) from None


def print_table(columns: list[str], rows: list[tuple]) -> str:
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


def identity_from(roles, user):
    from opentabular.security import Identity

    return Identity(user, list(roles)) if roles or user else None


def with_query_options(fn):
    for opt in reversed(query_options):
        fn = opt(fn)
    return fn


def build_query(measures, group_by, filters, order_by, limit) -> Query:
    return Query(list(measures), list(group_by), list(filters), list(order_by), limit)


@click.group()
@click.version_option(__version__, prog_name="otab")
def main() -> None:
    """OpenTabular: a semantic layer on TMDL and DAX."""
