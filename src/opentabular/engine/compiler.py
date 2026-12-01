"""Compile a semantic query (measures + group-by columns + filters) to SQL.

How DAX evaluation is mapped onto SQL
-------------------------------------
A semantic query behaves like DAX `SUMMARIZECOLUMNS`: the group-by columns and
the query filters form the *filter context*, and every measure is evaluated in
that context.

1. Each measure expression is walked while tracking the filter context.
   `CALCULATE` produces a modified context (filters added, replaced or removed,
   time intelligence applied) for the expression inside it.
2. Every aggregation (`SUM`, `SUMX`, `COUNTROWS`, ...) met during the walk
   becomes a *leaf*: one aggregate over one base table under one context.
   Identical leaves are shared between measures.
3. Each leaf compiles to its own `SELECT ... GROUP BY` over the base table
   joined to the dimensions it needs (many-to-one joins only, so no fan-out).
   A leaf is grouped only by the group-by columns that are still active in its
   context and that can filter its base table.
4. A *spine* of group-by combinations is built, every leaf is joined to it on
   the keys they share, and the measure arithmetic is applied on top. Rows
   where every measure is blank are dropped, as SUMMARIZECOLUMNS does.

Because a leaf that removed a filter (for example `ALL(Product)`) simply has
fewer keys, "percent of total" style measures fall out of the join naturally.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from opentabular.dax import DaxSyntaxError, parse_dax
from opentabular.dax import ast as A
from opentabular.engine.assembly import AssemblyMixin
from opentabular.engine.calcgroups import CalcGroupsMixin
from opentabular.engine.common import (
    ColKey,
    CompiledQuery,
    CompileError,
    Ctx,
    Filter,
    Leaf,
    NestedLeaf,
    Query,
    TableLeaf,
    _k,
)
from opentabular.engine.dialect import DuckDBDialect
from opentabular.engine.expressions import MeasureExpressionsMixin
from opentabular.engine.filters import FilterContextMixin
from opentabular.engine.iterators import IteratorsMixin
from opentabular.engine.leaves import LeavesMixin
from opentabular.engine.rows import RowExpressionsMixin
from opentabular.engine.timeintel import TimeIntelligenceMixin
from opentabular.model import CalcItem, Column, Measure, Model, ModelError, Table


class QueryCompiler(
    MeasureExpressionsMixin,
    IteratorsMixin,
    RowExpressionsMixin,
    FilterContextMixin,
    TimeIntelligenceMixin,
    CalcGroupsMixin,
    LeavesMixin,
    AssemblyMixin,
):
    """Compiles semantic queries over one model. Its methods are grouped by
    concern into the mixins imported above; this class holds the state, the
    public entry points, parsing and name resolution."""

    def __init__(
        self,
        model: Model,
        relation_for: Callable[[Table], str] | None = None,
        dialect: DuckDBDialect | None = None,
        allow_adhoc_measures: bool = False,
        row_filters: dict[str, str] | None = None,
        user: str | None = None,
        hidden: tuple[set[str], set[tuple[str, str]]] | None = None,
    ):
        """`row_filters` maps a table name to a DAX condition that every query
        must respect (row-level security); `user` is what USERNAME() returns."""
        self.model = model
        self.d = dialect or DuckDBDialect()
        self.relation_for = relation_for or self._default_relation
        self.allow_adhoc = allow_adhoc_measures
        self._parsed: dict[str, A.Node] = {}
        self.row_cols: frozenset[int] = frozenset()  # set only in nested compilers
        self._seq = [0]  # query block counter, shared with nested compilers so names never clash
        self._measuring: list[Measure] = []  # SELECTEDMEASURE() inside a calculation item
        # Object-level security: what this viewer cannot reference. Checks are
        # suspended (`_trusted`) inside calculated columns and row filters,
        # which the model evaluates on the viewer's behalf.
        self._hidden_tables, self._hidden_cols = hidden or (set(), set())
        self._trusted = 0
        self._calc_grouped: set[tuple[str, str]] = set()  # grouped calculation-group columns
        self._calc_items: list[CalcItem] = []  # the items the query shows
        self.user = user
        self.defined: dict[str, Measure] = {}  # measures defined by the query itself
        self._calc: dict[ColKey, A.Node] = {}
        self._calc_stack: list[ColKey] = []
        self.security: dict[str, A.Node] = {}
        self.query_filters: tuple[Filter, ...] = ()  # set by compile()
        self._trusted = 1
        for table, dax in (row_filters or {}).items():
            t = self.model.table(table)
            try:
                node = self._rowify(self._parse(dax, f"row filter on '{t.name}'"), _k(t.name), {}, {})
            except CompileError as e:
                raise type(e)(f"row filter on '{t.name}': {e}") from None
            self.security[_k(t.name)] = node
        self._trusted = 0

    def _child(self) -> QueryCompiler:
        """A compiler for an inner query, sharing this one's configuration."""
        sub = QueryCompiler(self.model, self.relation_for, self.d, self.allow_adhoc)
        sub._parsed, sub._calc, sub._seq = self._parsed, self._calc, self._seq
        sub.security, sub.user, sub.defined = self.security, self.user, self.defined
        sub._measuring, sub._calc_grouped = self._measuring, self._calc_grouped
        sub._hidden_tables, sub._hidden_cols = self._hidden_tables, self._hidden_cols
        sub.leaves = {}
        return sub

    def _register(self, leaf: Leaf | NestedLeaf | TableLeaf) -> str:
        """Name a query block (a CTE), reusing the name of an identical one."""
        if leaf not in self.leaves:
            self.leaves[leaf] = f"l{self._seq[0]}"
            self._seq[0] += 1
        return self.leaves[leaf]

    def _find_measure(self, name: str) -> Measure | None:
        return self.defined.get(_k(name)) or self.model.find_measure(name)

    def _default_relation(self, table: Table) -> str:
        name = self.d.quote(table.entity_name or table.name)
        if table.schema_name:
            return f"{self.d.quote(table.schema_name)}.{name}"
        return name

    # -- public ----------------------------------------------------------
    def compile(self, query: Query) -> CompiledQuery:
        self.leaves: dict[Leaf | NestedLeaf | TableLeaf, str] = {}
        self._seq[0] = 0
        self.row_cols = frozenset()
        self.group_cols: list[Column] = [self._parse_group_col(g) for g in query.group_by]
        if len({(_k(c.table), _k(c.name)) for c in self.group_cols}) != len(self.group_cols):
            raise CompileError("group_by lists the same column twice")
        self.defined = {}
        if query.defines and not self.allow_adhoc:
            raise CompileError("DEFINE MEASURE is an ad-hoc measure (ad-hoc measures are disabled for this interface)")
        for home, name, node in query.defines:
            self.defined[_k(name)] = Measure(name, home, "(defined in the query)")
            self._parsed[_k(name)] = node  # type: ignore[assignment]
        plain = [f for f in query.filters if not isinstance(f, A.Node)]
        self.query_filters = tuple(self._parse_query_filter(f) for f in plain)
        if not query.measures and not self.group_cols:
            raise CompileError("a query needs at least one measure or one group_by column")

        base = Ctx(group=tuple(range(len(self.group_cols))), filters=self.query_filters)
        parsed = tuple(A.Call("KEEPFILTERS", (f,)) for f in query.filters if isinstance(f, A.Node))
        if parsed:
            # Filters of a DAX query are evaluated outside the grouping, then
            # restrict the result; they never replace a grouping.
            fctx = self._apply_filters(Ctx(filters=self.query_filters), parsed, {}, query_level=True)
            base = replace(base, filters=fctx.filters, time_col=fctx.time_col, time_ops=fctx.time_ops,
                           userel=fctx.userel)
            self.query_filters = fctx.filters
        base, calc_col = self._calc_setup(base)
        measures: list[tuple[str, str, Measure | None]] = []  # (name, sql, model measure)
        for spec in query.measures:
            name, node, m = self._resolve_measure_spec(spec)
            if m is not None:
                stack: tuple[str, ...] = (_k(m.name),)
            else:  # a DAX query may name an output after the measure it shows
                stack = () if isinstance(spec, tuple) else (_k(name),)
            try:
                if calc_col is not None:  # one expression per calculation item shown
                    table = self.model.table(self.group_cols[calc_col].table)
                    whens = []
                    for item in self._calc_items:
                        ictx = replace(base, calc=(_k(table.name), item.name))
                        value = table.calc_value(self.group_cols[calc_col], item)
                        lit = self.d.string(value) if isinstance(value, str) else str(value)
                        sql_item = (self._scalar(A.BareRef(m.name), ictx, {}, ()) if m is not None
                                    else self._scalar(node, ictx, {}, stack))
                        whens.append(f"WHEN {lit} THEN {sql_item}")
                    sql = f'(CASE "s"."g{calc_col}" {" ".join(whens)} END)' if whens else "NULL"
                elif base.calc is not None and m is not None:
                    sql = self._scalar(A.BareRef(m.name), base, {}, ())
                else:
                    sql = self._scalar(node, base, {}, stack)
            except CompileError as e:
                raise type(e)(f"in measure [{name}]: {e}") from None
            measures.append((name, sql, m))
        if len({_k(m[0]) for m in measures}) != len(measures):
            raise CompileError("the same measure name is requested twice")
        return self._assemble(query, measures)

    # -- query parsing ---------------------------------------------------
    def _parse(self, text: str, what: str) -> A.Node:
        try:
            return parse_dax(text)
        except DaxSyntaxError as e:
            raise CompileError(f"{what}: {e}") from None

    def _visible(self, table: str, column: str | None = None) -> None:
        """Object-level security: a hidden object is reported as missing."""
        if self._trusted:
            return
        if _k(table) in self._hidden_tables:
            raise CompileError(f"unknown table '{table}'")
        if column is not None and (_k(table), _k(column)) in self._hidden_cols:
            raise CompileError(f"Unknown column '{table}'[{column}]")

    def _column(self, table: str, column: str) -> Column:
        try:
            col = self.model.column(table, column)
        except ModelError as e:
            raise CompileError(str(e)) from None
        self._visible(col.table, col.name)
        return col

    def _calc_ast(self, col: Column) -> A.Node:
        """The row-level expression of a calculated column, in canonical form."""
        key = (_k(col.table), _k(col.name))
        if key not in self._calc:
            if key in self._calc_stack:
                raise CompileError(f"calculated column '{col.table}'[{col.name}] refers to itself")
            self._calc_stack.append(key)
            self._trusted += 1
            try:
                node = self._parse(col.expression or "", f"calculated column '{col.table}'[{col.name}]")
                self._calc[key] = self._rowify(node, _k(col.table), {}, {})
                self._expr_tables(self._calc[key])  # also checks nested calculated columns
            except CompileError as e:
                raise type(e)(f"in calculated column '{col.table}'[{col.name}]: {e}") from None
            finally:
                self._trusted -= 1
                self._calc_stack.pop()
        return self._calc[key]

    def _expr_tables(self, node: A.Node | None) -> set[str]:
        """Tables a row-level expression reads, through calculated columns too."""
        out: set[str] = set()
        if node is None:
            return out
        for n in A.walk(node):
            if isinstance(n, A.ColumnRef):
                out.add(_k(n.table))
                col = self.model.column(n.table, n.column)
                if col.expression is not None:
                    out |= self._expr_tables(self._calc_ast(col))
        return out

    def _colsql(self, table: str, column: str) -> str:
        col = self.model.column(table, column)
        return f"{self.d.quote(self.model.table(table).name)}.{self.d.quote(col.physical_name)}"

    def _parse_group_col(self, spec: str) -> Column:
        node = self._parse(spec, f"group_by {spec!r}")
        if not isinstance(node, A.ColumnRef):
            raise CompileError(f"group_by {spec!r}: expected Table[Column]")
        return self._column(node.table, node.column)

    def _parse_query_filter(self, spec: object) -> Filter:
        if isinstance(spec, dict):
            node = self._filter_from_dict(spec)
        else:
            node = self._parse(str(spec), f"filter {spec!r}")
        flt = self._bool_filter(node, {})
        if flt is None:
            raise CompileError(f"filter {spec!r}: expected a condition on a column")
        if len(flt.tables) != 1:
            raise CompileError(f"filter {spec!r}: a query filter may reference one table only")
        return flt

    def _filter_from_dict(self, spec: dict) -> A.Node:
        try:
            col = self._parse(str(spec["column"]), "filter column")
            op = str(spec.get("op", "=")).strip().lower()
            value = spec["value"]
        except KeyError as e:
            raise CompileError(f"filter is missing key {e}") from None
        if not isinstance(col, A.ColumnRef):
            raise CompileError(f"filter column {spec['column']!r}: expected Table[Column]")

        def lit(v) -> A.Node:
            if isinstance(v, bool):
                return A.Bool(v)
            if isinstance(v, (int, float)):
                return A.Num(repr(v)) if v >= 0 else A.Unary("-", A.Num(repr(-v)))
            return A.Str(str(v))

        if op in ("in", "not in", "not_in"):
            if not isinstance(value, (list, tuple)):
                raise CompileError("filter with op 'in' needs a list value")
            node: A.Node = A.Binary("IN", col, A.SetLiteral(tuple(lit(v) for v in value)))
            return node if op == "in" else A.Unary("NOT", node)
        op = {"!=": "<>", "==": "="}.get(op, op)
        if op not in ("=", "<>", "<", "<=", ">", ">="):
            raise CompileError(f"unknown filter op {op!r}")
        return A.Binary(op, col, lit(value))

    def _resolve_measure_spec(self, spec: object) -> tuple[str, A.Node, Measure | None]:
        if isinstance(spec, tuple):  # (output name, parsed DAX), from a DAX query
            name, node = spec
            target = None
            if isinstance(node, A.BareRef):
                target = self._find_measure(node.name)
            elif isinstance(node, A.ColumnRef) and self.model.has_table(node.table) \
                    and self.model.table(node.table).column(node.column) is None:
                target = self._find_measure(node.column)
            if target is not None and _k(target.name) not in self.defined:
                return name, self._measure_ast(target), target  # a model measure: governed
            if not self.allow_adhoc:
                raise CompileError(
                    f'"{name}" is an ad-hoc expression (ad-hoc measures are disabled for this interface); '
                    "ask for a model measure, as in \"Name\", [Measure]"
                )
            return name, node, None
        text = str(spec).strip()
        name = text[1:-1] if text.startswith("[") and text.endswith("]") else text
        m = self._find_measure(name)
        if m is not None:
            return m.name, self._measure_ast(m), m
        if "=" in text:
            if not self.allow_adhoc:
                raise CompileError(
                    f"unknown measure {spec!r} (ad-hoc measures are disabled for this interface)"
                )
            name, _, dax = text.partition("=")
            name = name.strip().strip("[]")
            if not name:
                raise CompileError(f"ad-hoc measure {spec!r} needs a name: 'Name = <DAX>'")
            return name, self._parse(dax, f"measure [{name}]"), None
        raise CompileError(f"unknown measure {spec!r}")

    def _measure_ast(self, m: Measure) -> A.Node:
        key = _k(m.name)
        if key not in self._parsed:
            self._parsed[key] = self._parse(m.expression, f"measure [{m.name}]")
        return self._parsed[key]

    # -- name resolution -------------------------------------------------
    def _table_of(self, node: A.Node) -> Table | None:
        if isinstance(node, (A.NameRef, A.TableRef)) and self.model.has_table(node.name):
            table = self.model.table(node.name)
            self._visible(table.name)
            return table
        return None

    def _resolve_colref(self, node: A.ColumnRef) -> Column | Measure:
        if not self.model.has_table(node.table):
            raise CompileError(f"unknown table '{node.table}'")
        self._visible(self.model.table(node.table).name)
        col = self.model.table(node.table).column(node.column)
        if col is not None:
            return self._column(node.table, node.column)
        m = self._find_measure(node.column)
        if m is not None:
            return m
        raise CompileError(f"unknown column '{node.table}'[{node.column}]")




def compile_query(
    model: Model,
    query: Query,
    relation_for: Callable[[Table], str] | None = None,
    allow_adhoc_measures: bool = False,
) -> CompiledQuery:
    return QueryCompiler(model, relation_for, allow_adhoc_measures=allow_adhoc_measures).compile(query)
