"""otab add-data: files into model tables."""
from __future__ import annotations

import click

from opentabular.cli.base import main, project_option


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
