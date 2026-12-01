"""A project = a TMDL model + a connection + the binding of model tables to
physical relations. Described by an `opentabular.yml` file:

    model: definition            # folder of .tmdl files
    connection:
      type: duckdb
      database: ":memory:"       # or a path to a .duckdb file
    sources:                     # optional, per model table
      Sales: data/sales.csv      # a .csv / .parquet file, exposed as a view
      Product: {table: analytics.dim_product}   # an existing relation

A table with no `sources` entry is read from the relation named by its TMDL
entity partition (`schemaName`.`entityName`), or by the table name.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from opentabular.engine import (
    CompiledQuery,
    CompileError,
    OutputColumn,
    Query,
    QueryCompiler,
    UnsupportedError,
)
from opentabular.engine.connections import FILE_READERS as _FILE_READERS
from opentabular.engine.connections import ConnectionError_, Engine, open_engine
from opentabular.engine.lineage import measure_lineage, used_by
from opentabular.model import Measure, Model, Table
from opentabular.model.tmdl import load_model
from opentabular.security import Identity, SecurityError, hidden_objects, row_filters

CONFIG_NAME = "opentabular.yml"


class ProjectError(Exception):
    pass


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple]
    sql: str
    meta: list[OutputColumn] = field(default_factory=list)  # one per column

    def records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, r)) for r in self.rows]


@dataclass
class Issue:
    level: str  # error | unsupported | warning | info
    where: str
    message: str


@dataclass
class Project:
    root: Path
    model: Model
    config: dict = field(default_factory=dict)
    _con: Any = None

    # -- loading ---------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path = ".") -> "Project":
        path = Path(path)
        if path.is_file() and path.suffix in (".yml", ".yaml"):
            cfg_file, root = path, path.parent
        elif (path / CONFIG_NAME).is_file():
            cfg_file, root = path / CONFIG_NAME, path
        elif path.exists():
            # No config: treat the path itself as the TMDL folder or file.
            root = path if path.is_dir() else path.parent
            return cls(root=root, model=load_model(path))
        else:
            raise ProjectError(f"no such project: {path}")
        config = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
        if not isinstance(config, dict):
            raise ProjectError(f"{cfg_file}: expected a mapping at the top level")
        security = config.get("security")
        if isinstance(security, dict) and security.get("users_file"):
            # People and password hashes kept apart from the model, out of git.
            users_path = root / str(security["users_file"])
            users = []
            if users_path.is_file():
                data = yaml.safe_load(users_path.read_text(encoding="utf-8")) or []
                users = data.get("users", []) if isinstance(data, dict) else data
                if not isinstance(users, list):
                    raise ProjectError(f"{users_path}: expected a list of users")
            if security.get("users"):
                raise ProjectError(f"{cfg_file}: list users either in security.users or in users_file, not both")
            config = {**config, "security": {**security, "users": users}}
        model = load_model(root / str(config.get("model", "definition")))
        return cls(root=root, model=model, config=config)

    # -- physical binding ------------------------------------------------
    def _source(self, table: Table) -> dict:
        sources = self.config.get("sources") or {}
        for name, spec in sources.items():
            if str(name).casefold() == table.name.casefold():
                if isinstance(spec, str):
                    is_file = Path(spec).suffix.lower() in _FILE_READERS
                    return {"file": spec} if is_file else {"table": spec}
                if isinstance(spec, dict):
                    return spec
                raise ProjectError(f"sources.{name}: expected a path, a table name or a mapping")
        return {}

    def _view_name(self, table: Table) -> str:
        return table.entity_name or table.name

    def relation_for(self, table: Table) -> str:
        q = lambda s: '"' + s.replace('"', '""') + '"'  # noqa: E731
        src = self._source(table)
        if "file" in src:
            return q(self._view_name(table))
        if "table" in src:
            return ".".join(q(p) for p in str(src["table"]).split("."))
        name = q(table.entity_name or table.name)
        return f"{q(table.schema_name)}.{name}" if table.schema_name else name

    # -- connection ------------------------------------------------------
    def engine(self) -> Engine:
        """The database this project runs on, opened on first use."""
        if self._con is not None:
            return self._con
        files: dict[str, Path] = {}
        for table in self.model.tables.values():
            src = self._source(table)
            if "file" not in src:
                continue
            file = (self.root / str(src["file"])).resolve()
            if file.suffix.lower() not in _FILE_READERS:
                raise ProjectError(f"sources.{table.name}: unsupported file type {file.suffix}")
            if not file.exists():
                raise ProjectError(f"sources.{table.name}: file not found: {file}")
            files[self._view_name(table)] = file
        try:
            self._con = open_engine(self.config.get("connection") or {}, self.root, files)
        except ConnectionError_ as e:
            raise ProjectError(str(e)) from None
        return self._con

    def _query(self, sql: str) -> list[tuple]:
        try:
            return self.engine().query(sql)
        except ConnectionError_ as e:
            raise ProjectError(str(e)) from None

    def connect(self):
        """The underlying driver connection (a DuckDB connection by default)."""
        return self.engine().raw

    # -- queries ---------------------------------------------------------
    def compiler(self, allow_adhoc_measures: bool = False, identity: Identity | None = None) -> QueryCompiler:
        """`identity` selects the row-level security to apply; None means no
        restriction (a developer working on the model)."""
        try:
            filters = row_filters(self.model, identity)
        except SecurityError as e:
            raise CompileError(str(e)) from None
        return QueryCompiler(
            self.model, self.relation_for, allow_adhoc_measures=allow_adhoc_measures,
            row_filters=filters, user=identity.name if identity else None,
            hidden=hidden_objects(self.model, identity),
        )

    def compile(self, query: Query, allow_adhoc_measures: bool = False,
                identity: Identity | None = None) -> CompiledQuery:
        return self.compiler(allow_adhoc_measures, identity).compile(query)

    def run(self, query: Query, allow_adhoc_measures: bool = False,
            identity: Identity | None = None) -> Result:
        compiled = self.compile(query, allow_adhoc_measures, identity)
        rows = self._query(compiled.sql)
        return Result([c.name for c in compiled.columns], rows, compiled.sql, compiled.columns)

    def run_dax(self, text: str, allow_adhoc_measures: bool = False,
                identity: Identity | None = None) -> Result:
        """Run a DAX query (EVALUATE ...). Columns are named as Power BI names
        them: Table[Column] for columns, [Name] for measures."""
        from opentabular.dax import ast as A
        from opentabular.dax.query import DaxQueryError, parse_dax_query

        try:
            dq = parse_dax_query(text)
        except DaxQueryError as e:
            raise CompileError(str(e)) from None
        group_by = [f"'{c.table}'[{c.column}]" for c in dq.group_by]
        query = Query(measures=list(dq.measures), group_by=group_by, filters=list(dq.filters),
                      limit=dq.limit, defines=list(dq.defines))
        compiler = self.compiler(allow_adhoc_measures, identity)
        probe = compiler.compile(Query(query.measures, group_by, query.filters, defines=query.defines))
        by_source = {(c.source or "").casefold(): c.name for c in probe.columns if c.kind == "dimension"}
        by_measure = {c.name.casefold(): c.name for c in probe.columns if c.kind == "measure"}
        for expr, desc in dq.order_by:
            name = None
            if isinstance(expr, A.ColumnRef):
                col = self.model.table(expr.table).column(expr.column) if self.model.has_table(expr.table) else None
                if col is not None:
                    name = by_source.get(f"{col.table}[{col.name}]".casefold())
                else:
                    name = by_measure.get(expr.column.casefold())
            elif isinstance(expr, A.BareRef):
                name = by_measure.get(expr.name.casefold())
            if name is None:
                raise CompileError("ORDER BY and TOPN can only order by a column or measure of the result")
            query.order_by.append(name + (" desc" if desc else ""))
        compiled = compiler.compile(query)
        rows = self._query(compiled.sql)
        names = [f"[{c.name}]" if c.kind == "measure" else str(c.source) for c in compiled.columns]
        return Result(names, rows, compiled.sql, compiled.columns)

    # -- validation ------------------------------------------------------
    def validate(self, check_sources: bool = False) -> list[Issue]:
        """Static checks; with `check_sources`, also verify that every bound
        column exists in the database."""
        issues = [Issue("error", "model", m) for m in self.model.structural_issues()]
        issues += [
            Issue("warning", "model", f"{u} is present in the TMDL but not used by the engine yet")
            for u in self.model.unsupported
        ]
        compiler = self.compiler()
        for role in self.model.roles.values():
            for table, dax in role.table_filters.items():
                try:
                    QueryCompiler(self.model, self.relation_for, row_filters={table: dax}, user="someone")
                except (UnsupportedError, CompileError) as e:
                    level = "unsupported" if isinstance(e, UnsupportedError) else "error"
                    issues.append(Issue(level, f"role '{role.name}'", str(e)))
                except Exception as e:  # noqa: BLE001 - unknown table and the like
                    issues.append(Issue("error", f"role '{role.name}'", str(e)))
        sample = next((m for m in self.model.all_measures() if not m.is_hidden), None)
        for table in self.model.tables.values():
            if table.is_calc_group and sample is not None:
                for item in table.calc_items or []:
                    try:
                        compiler.check_calc_item(table, item, sample)
                    except UnsupportedError as e:
                        issues.append(Issue("unsupported", f"'{table.name}' item '{item.name}'", str(e)))
                    except CompileError as e:
                        issues.append(Issue("error", f"'{table.name}' item '{item.name}'", str(e)))
            for col in table.columns.values():
                if col.expression is None:
                    continue
                where = f"'{table.name}'[{col.name}]"
                try:
                    compiler._calc_ast(col)
                except UnsupportedError as e:
                    issues.append(Issue("unsupported", where, str(e)))
                except CompileError as e:
                    issues.append(Issue("error", where, str(e)))
            for m in table.measures.values():
                where = f"[{m.name}]"
                try:
                    compiler.check_measure(m)
                except UnsupportedError as e:
                    issues.append(Issue("unsupported", where, _strip_prefix(str(e), m.name)))
                except CompileError as e:
                    issues.append(Issue("error", where, _strip_prefix(str(e), m.name)))
                if not m.description and not m.is_hidden:
                    issues.append(Issue(
                        "info", where, "no description (/// comment); AI clients rely on descriptions"
                    ))
        from opentabular.selfservice import dashboards

        found, broken = dashboards.load_all(self.root)
        issues += [Issue("error", "dashboard", e) for e in broken]
        for dash in found:
            issues += [Issue("error", "dashboard", e) for e in dashboards.check(self, dash)]
        if check_sources:
            engine = self.engine()
            for table in self.model.tables.values():
                if table.is_calc_group:
                    continue
                cols = [c for c in table.columns.values() if c.expression is None]
                if not cols:
                    continue
                rel = self.relation_for(table)
                try:
                    have = engine.columns(rel)
                except Exception as e:  # noqa: BLE001 - surface any driver error
                    issues.append(Issue("error", f"'{table.name}'", f"cannot read {rel}: {e}"))
                    continue
                for c in cols:
                    if c.physical_name.casefold() not in have:
                        issues.append(Issue(
                            "error", f"'{table.name}'[{c.name}]",
                            f"source column {c.physical_name!r} not found in {rel}",
                        ))
        return issues

    # -- catalogue -------------------------------------------------------
    def _can_see(self, identity: Identity | None):
        """A test for object-level security: can this viewer see a table,
        a column, or a measure (whose lineage must avoid hidden objects)?"""
        tables, cols = hidden_objects(self.model, identity)

        def table_ok(name: str) -> bool:
            return name.casefold() not in tables

        def column_ok(table: str, column: str) -> bool:
            return table_ok(table) and (table.casefold(), column.casefold()) not in cols

        def measure_ok(m: Measure) -> bool:
            if not tables and not cols:
                return True
            lin = measure_lineage(self.model, m)
            if not all(table_ok(t) for t in lin["tables"]):
                return False
            for ref in lin["columns"]:
                t, _, c = ref[1:-1].partition("'[")
                if not column_ok(t, c):
                    return False
            return True

        return table_ok, column_ok, measure_ok

    def describe(self, include_hidden: bool = False, include_dax: bool = True,
                 identity: Identity | None = None) -> dict:
        """A JSON-serialisable description of the model, meant for people and
        for AI clients choosing measures and dimensions. With `identity`,
        objects hidden from that viewer are left out."""
        table_ok, column_ok, measure_ok = self._can_see(identity)
        tables = []
        for t in self.model.tables.values():
            if (t.is_hidden and not include_hidden) or not table_ok(t.name):
                continue
            tables.append({
                "name": t.name,
                "description": t.description,
                **({"calculation_items": [i.name for i in t.calc_items]} if t.is_calc_group else {}),
                "columns": [
                    {"ref": f"'{t.name}'[{c.name}]", "name": c.name, "type": c.data_type,
                     "description": c.description}
                    for c in t.columns.values()
                    if (include_hidden or not c.is_hidden) and column_ok(t.name, c.name)
                ],
            })
        measures = []
        for m in self.model.all_measures():
            if (m.is_hidden and not include_hidden) or not measure_ok(m):
                continue
            entry = {"name": m.name, "table": m.table, "description": m.description,
                     "format": m.format_string, "folder": m.display_folder,
                     "owner": m.owner, "trust": m.trust}
            if include_dax:
                entry["dax"] = m.expression
            measures.append(entry)
        rels = [
            {"from": f"'{r.from_table}'[{r.from_column}]", "to": f"'{r.to_table}'[{r.to_column}]",
             "active": r.is_active}
            for r in self.model.relationships
        ]
        return {"model": self.model.name, "tables": tables, "measures": measures, "relationships": rels,
                "roles": [r.name for r in self.model.roles.values()]}


    # -- lineage and search ----------------------------------------------
    def lineage(self, measure: Measure) -> dict:
        """Where a measure's numbers come from: the measures and columns it is
        built on, the physical relations behind them, and what depends on it."""
        info = measure_lineage(self.model, measure)
        sources = []
        for name in info["tables"]:
            t = self.model.table(name)
            cols = [c for c in info["columns"] if c.startswith(f"'{t.name}'[")]
            sources.append({
                "table": t.name,
                "relation": self.relation_for(t).replace('"', ""),
                "columns": {
                    c: self.model.column(t.name, c[len(t.name) + 3:-1]).physical_name for c in cols
                },
            })
        info["sources"] = sources
        info["used_by"] = used_by(self.model, measure)
        return info

    def explain(self, name: str, identity: Identity | None = None) -> dict | None:
        m = self.model.find_measure(name.strip().strip("[]"))
        if m is None or not self._can_see(identity)[2](m):
            return None
        return {"name": m.name, "table": m.table, "description": m.description,
                "format": m.format_string, "folder": m.display_folder, "owner": m.owner,
                "trust": m.trust, "dax": m.expression, "lineage": self.lineage(m)}

    def search(self, text: str, limit: int = 20, identity: Identity | None = None) -> list[dict]:
        """Find measures and columns by words in their name, description or
        folder. Every word must match somewhere; name matches rank first."""
        words = [w for w in text.casefold().split() if w]
        if not words:
            return []
        table_ok, column_ok, measure_ok = self._can_see(identity)
        hits: list[tuple[int, dict]] = []

        def score(name: str, *others: str | None) -> int:
            name_l = name.casefold()
            rest = " ".join(o.casefold() for o in others if o)
            total = 0
            for w in words:
                if w in name_l:
                    total += 3 if name_l == w or name_l.startswith(w) else 2
                elif w in rest:
                    total += 1
                else:
                    return 0
            return total

        for m in self.model.all_measures():
            if m.is_hidden or not measure_ok(m):
                continue
            s = score(m.name, m.description, m.display_folder)
            if s:
                hits.append((s, {"kind": "measure", "name": m.name, "description": m.description,
                                 "trust": m.trust}))
        for t in self.model.tables.values():
            if t.is_hidden:
                continue
            for c in t.columns.values():
                if c.is_hidden or not column_ok(t.name, c.name):
                    continue
                s = score(c.name, c.description, t.name)
                if s:
                    hits.append((s, {"kind": "column", "name": f"'{t.name}'[{c.name}]",
                                     "description": c.description}))
        hits.sort(key=lambda h: (-h[0], h[1]["kind"] != "measure", h[1]["name"]))
        return [h for _, h in hits[:limit]]


def _strip_prefix(message: str, measure: str) -> str:
    prefix = f"in measure [{measure}]: "
    return message[len(prefix):] if message.startswith(prefix) else message
