"""No-code dashboards, kept as YAML files in the project's `dashboards/` folder.

    # dashboards/sales-overview.yml
    title: Sales overview
    description: Revenue and volume for the sales team.
    filters:                       # slicers shown above the tiles
      - "'Date'[Year]"
      - Product[Category]
    tiles:
      - title: Revenue
        type: number               # number | line | bar | table
        measures: [Total Sales]
        layout: {x: 0, y: 0, w: 3, h: 3}
      - title: Revenue by month
        type: line
        measures: [Total Sales, Sales LY]
        group_by: ["'Date'[Year Month]"]
        layout: {x: 3, y: 0, w: 9, h: 7}
      - title: Top products
        type: bar
        measures: [Total Sales]
        group_by: [Product[Product Name]]
        order_by: [Total Sales desc]
        limit: 10
        filters: ['Product[Category] = "Bikes"']

`layout` places a tile on a grid of 12 columns and rows of 40 pixels: `x` and
`y` are its top-left cell (from 0), `w` and `h` its width and height in cells.
It is what dragging and resizing in the browser writes. Tiles without one are
placed in order, in the first free space; tiles that overlap are pushed down.
(`width: 1..4`, quarters of the page, is still read for older dashboards.)

A dashboard holds no numbers and no SQL: every tile names measures from the
model, so it shows what the model says, under each viewer's row-level
security. Dashboards are built and changed from the browser, or edited here
and reviewed in git like the rest of the project; `otab validate` checks that
every tile still compiles.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from opentabular.engine import CompileError, Query

TYPES = ("number", "line", "bar", "table")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
FOLDER = "dashboards"
COLUMNS = 12  # the layout grid
MAX_ROWS = 40  # tallest tile, in grid rows


class DashboardError(Exception):
    pass


@dataclass
class Tile:
    type: str
    measures: list[str]
    title: str | None = None
    group_by: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    order_by: list[str] = field(default_factory=list)
    limit: int | None = None
    width: int | None = None  # older dashboards: quarters of the page
    layout: dict[str, int] | None = None  # x, y, w, h on the grid

    def query(self, extra_filters: list[str] | None = None) -> Query:
        return Query(list(self.measures), list(self.group_by), list(self.filters) + list(extra_filters or []),
                     list(self.order_by), self.limit)

    def as_dict(self) -> dict:
        out: dict = {"title": self.title, "type": self.type, "measures": self.measures}
        for key in ("group_by", "filters", "order_by"):
            if getattr(self, key):
                out[key] = getattr(self, key)
        if self.limit is not None:
            out["limit"] = self.limit
        if self.layout is not None:
            out["layout"] = _Layout(self.layout)
        elif self.width is not None:
            out["width"] = self.width
        if self.title is None:
            del out["title"]
        return out


@dataclass
class Dashboard:
    slug: str
    title: str
    description: str | None = None
    filters: list[str] = field(default_factory=list)
    tiles: list[Tile] = field(default_factory=list)

    def as_dict(self) -> dict:
        out: dict = {"title": self.title}
        if self.description:
            out["description"] = self.description
        if self.filters:
            out["filters"] = self.filters
        out["tiles"] = [t.as_dict() for t in self.tiles]
        return out


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:64].strip("-")
    return slug or "dashboard"


def _strings(value, what: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise DashboardError(f"{what}: expected a list of names")
    return [v.strip() for v in value]


def _layout(value, where: str) -> dict[str, int] | None:
    """A tile's place on the grid: whole numbers, inside the 12 columns."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"x", "y", "w", "h"}:
        raise DashboardError(f"{where}: layout needs x, y, w and h, e.g. {{x: 0, y: 0, w: 6, h: 6}}")
    for key, v in value.items():
        if not isinstance(v, int) or isinstance(v, bool):
            raise DashboardError(f"{where}: layout {key} must be a whole number")
    x, y, w, h = value["x"], value["y"], value["w"], value["h"]
    if not (0 <= x < COLUMNS and 1 <= w <= COLUMNS and x + w <= COLUMNS):
        raise DashboardError(f"{where}: layout must fit in {COLUMNS} columns (0 <= x, 1 <= w, x + w <= {COLUMNS})")
    if not (0 <= y <= 1000 and 1 <= h <= MAX_ROWS):
        raise DashboardError(f"{where}: layout y must be from 0 to 1000 and h from 1 to {MAX_ROWS}")
    return {"x": x, "y": y, "w": w, "h": h}


def parse(slug: str, spec) -> Dashboard:
    """Build a dashboard from its YAML mapping; raises on a malformed spec."""
    if not _SLUG.match(slug):
        raise DashboardError(f"{slug!r}: a dashboard name uses lower-case letters, digits and dashes")
    if not isinstance(spec, dict):
        raise DashboardError(f"{slug}: expected a mapping with a title and tiles")
    title = str(spec.get("title") or "").strip()
    if not title:
        raise DashboardError(f"{slug}: a dashboard needs a title")
    tiles = []
    raw_tiles = spec.get("tiles") or []
    if not isinstance(raw_tiles, list):
        raise DashboardError(f"{slug}: tiles must be a list")
    for n, t in enumerate(raw_tiles, 1):
        where = f"{slug}, tile {n}"
        if not isinstance(t, dict):
            raise DashboardError(f"{where}: expected a mapping")
        kind = str(t.get("type") or "table").strip().lower()
        if kind not in TYPES:
            raise DashboardError(f"{where}: type must be one of {', '.join(TYPES)}")
        measures = _strings(t.get("measures", t.get("measure")), f"{where}, measures")
        group_by = _strings(t.get("group_by"), f"{where}, group_by")
        if not measures and kind != "table":
            raise DashboardError(f"{where}: name at least one measure")
        if kind == "number" and group_by:
            raise DashboardError(f"{where}: a number tile shows totals; remove group_by or use a table")
        if kind in ("line", "bar") and len(group_by) != 1:
            raise DashboardError(f"{where}: a {kind} chart needs exactly one column in group_by")
        if kind == "table" and not measures and not group_by:
            raise DashboardError(f"{where}: a table needs measures or columns")
        limit, width = t.get("limit"), t.get("width")
        for name, v, lo, hi in (("limit", limit, 1, 5000), ("width", width, 1, 4)):
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi):
                raise DashboardError(f"{where}: {name} must be a whole number from {lo} to {hi}")
        title_t = t.get("title")
        tiles.append(Tile(kind, measures, str(title_t).strip() if title_t else None, group_by,
                          _strings(t.get("filters"), f"{where}, filters"),
                          _strings(t.get("order_by"), f"{where}, order_by"), limit, width,
                          _layout(t.get("layout"), where)))
    desc = spec.get("description")
    return Dashboard(slug, title, str(desc).strip() if desc else None,
                     _strings(spec.get("filters"), f"{slug}, filters"), tiles)


def folder(root: Path) -> Path:
    return Path(root) / FOLDER


def load(root: Path, slug: str) -> Dashboard:
    path = folder(root) / f"{slug}.yml"
    if not _SLUG.match(slug) or not path.is_file():
        raise DashboardError(f"no dashboard named {slug!r}")
    try:
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise DashboardError(f"{path.name}: not valid YAML: {e}") from None
    return parse(slug, spec)


def load_all(root: Path) -> tuple[list[Dashboard], list[str]]:
    """All dashboards that parse, and the errors of those that do not."""
    out, errors = [], []
    d = folder(root)
    for path in sorted(d.glob("*.yml")) if d.is_dir() else []:
        try:
            out.append(load(root, path.stem))
        except DashboardError as e:
            errors.append(str(e))
    return out, errors


def check(project, dash: Dashboard) -> list[str]:
    """Problems that would stop a tile or a slicer from showing."""
    problems = []
    compiler = project.compiler()
    for n, t in enumerate(dash.tiles, 1):
        try:
            compiler.compile(t.query())
        except CompileError as e:
            problems.append(f"{dash.slug}, tile {n} ({t.title or t.type}): {e}")
    for f in dash.filters:
        try:
            compiler.compile(Query([], [f]))
        except CompileError as e:
            problems.append(f"{dash.slug}, filter {f}: {e}")
    return problems


class _Layout(dict):
    """A tile's layout, written on one line: {x: 0, y: 0, w: 3, h: 3}."""


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(_Layout, lambda d, v: d.represent_mapping("tag:yaml.org,2002:map", v, flow_style=True))


def save(project, slug: str, spec: object, original: str | None = None) -> Dashboard:
    """Write a dashboard after checking that every tile compiles."""
    dash = parse(slug, spec)
    problems = check(project, dash)
    if problems:
        raise DashboardError("not saved: " + "; ".join(problems))
    d = folder(project.root)
    d.mkdir(exist_ok=True)
    path = d / f"{slug}.yml"
    if path.exists() and slug != original:
        raise DashboardError(f"a dashboard named {slug!r} already exists")
    header = "# Dashboard: tiles name measures from the model. Edit here or in the browser.\n"
    path.write_text(header + yaml.dump(dash.as_dict(), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100),
                    encoding="utf-8")
    if original and original != slug:
        old = d / f"{original}.yml"
        if _SLUG.match(original) and old.is_file():
            old.unlink()
    return dash


def delete(root: Path, slug: str) -> None:
    path = folder(root) / f"{slug}.yml"
    if not _SLUG.match(slug) or not path.is_file():
        raise DashboardError(f"no dashboard named {slug!r}")
    path.unlink()


def run(project, dash: Dashboard, filters: list[str], identity=None, max_rows: int = 5000) -> list[dict]:
    """Every tile's result, with the dashboard's selected filters applied.
    A failing tile reports its error without hiding the others."""
    out = []
    for t in dash.tiles:
        limit = t.limit or max_rows
        q = t.query(filters)
        q.limit = min(limit, max_rows) + 1
        try:
            r = project.run(q, identity=identity)
            out.append({"columns": [{"name": c.name, "kind": c.kind, "format": c.format_string,
                                     "source": c.source, "trust": c.trust, "owner": c.owner} for c in r.meta],
                        "rows": r.rows[:limit], "truncated": len(r.rows) > limit, "sql": r.sql})
        except CompileError as e:
            out.append({"error": str(e)})
    return out


def values(project, column: str, identity=None, limit: int = 500) -> list:
    """The values of one column the viewer can see, for a slicer."""
    r = project.run(Query([], [column], [], [], limit + 1), identity=identity)
    vals = [row[0] for row in r.rows]
    return sorted(vals[:limit], key=lambda v: (v is None, str(type(v)), v if v is not None else 0))
