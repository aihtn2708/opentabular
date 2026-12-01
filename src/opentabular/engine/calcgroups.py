"""Calculation groups: items applied to measures, and their dimension rows."""
from __future__ import annotations

from dataclasses import replace

from opentabular.dax import ast as A
from opentabular.engine.common import (
    CompileError,
    Ctx,
    Filter,
    Query,
    UnsupportedError,
    _k,
)
from opentabular.model import CalcItem, Measure, Table


class CalcGroupsMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    query_filters: tuple[Filter, ...]

    # -- calculation groups ----------------------------------------------
    def _is_calc_filter(self, f: Filter) -> bool:
        return bool(f.tables) and all(self.model.table(t).is_calc_group for t in f.tables)

    def _calc_setup(self, base: Ctx) -> tuple[Ctx, int | None]:
        """Take calculation groups out of the query: a grouped calculation
        column becomes one expression per item, and a filter on one picks the
        item to apply. Returns the context and the grouped calculation column."""
        self._calc_grouped.clear()
        calc_idx = [i for i, c in enumerate(self.group_cols) if self.model.table(c.table).is_calc_group]
        cfilters = [f for f in base.filters if self._is_calc_filter(f)]
        tables = {_k(self.group_cols[i].table) for i in calc_idx} | {t for f in cfilters for t in f.tables}
        if not tables:
            return base, None
        if len(tables) > 1:
            raise UnsupportedError("a query with more than one calculation group is not supported yet")
        table = self.model.table(next(iter(tables)))
        items = [it for it in table.calc_items or [] if all(self._static_eval(f.expr, table, it) for f in cfilters)]
        self._calc_items = items
        self.query_filters = tuple(f for f in self.query_filters if f not in cfilters)
        base = replace(base, filters=tuple(f for f in base.filters if f not in cfilters),
                       group=tuple(i for i in base.group if i not in calc_idx))
        for i in calc_idx:
            self._calc_grouped.add((_k(self.group_cols[i].table), _k(self.group_cols[i].name)))
        if calc_idx:
            name_col = table.calc_name_column()
            pick = next((i for i in calc_idx if self.group_cols[i] is name_col), calc_idx[0])
            return base, pick
        if len(items) != 1:
            raise CompileError(
                f"the filter on '{table.name}' selects {len(items)} calculation items; select exactly one, "
                "or group by the calculation group to see each of them"
            )
        return replace(base, calc=(_k(table.name), items[0].name)), None

    def _static_eval(self, node: A.Node, table: Table, item: CalcItem):
        """Evaluate a filter on a calculation group's columns for one item."""
        ev = lambda n: self._static_eval(n, table, item)  # noqa: E731
        if isinstance(node, A.ColumnRef):
            return table.calc_value(self.model.column(node.table, node.column), item)
        if isinstance(node, A.Num):
            return float(node.text)
        if isinstance(node, (A.Str, A.Bool)):
            return node.value
        if isinstance(node, A.Unary):
            v = ev(node.operand)
            return (not v) if node.op == "NOT" else (-v if node.op == "-" else v)
        if isinstance(node, A.Binary):
            if node.op == "IN" and isinstance(node.right, A.SetLiteral):
                return ev(node.left) in [ev(i) for i in node.right.items]
            a, b = ev(node.left), ev(node.right)
            ops = {"=": lambda: a == b, "<>": lambda: a != b, "<": lambda: a < b, "<=": lambda: a <= b,
                   ">": lambda: a > b, ">=": lambda: a >= b, "&&": lambda: bool(a and b),
                   "||": lambda: bool(a or b)}
            if node.op in ops:
                return ops[node.op]()
        if isinstance(node, A.Call) and node.name in ("TRUE", "FALSE") and not node.args:
            return node.name == "TRUE"
        if isinstance(node, A.Call) and node.name in ("AND", "OR", "NOT"):
            vals = [ev(a) for a in node.args]
            return all(vals) if node.name == "AND" else any(vals) if node.name == "OR" else not vals[0]
        raise UnsupportedError("this filter on a calculation group is not supported yet")

    def _item_ast(self, table_key: str, item_name: str) -> A.Node:
        key = f"\x00calc\x00{table_key}\x00{_k(item_name)}"
        if key not in self._parsed:
            item = next(i for i in self.model.table(table_key).calc_items or [] if i.name == item_name)
            self._parsed[key] = self._parse(item.expression, f"calculation item '{item.name}'")
        return self._parsed[key]

    def check_measure(self, measure: Measure) -> None:
        """Dry-compile one measure with no grouping; raises on any problem."""
        self.compile(Query(measures=[measure.name]))

    def check_calc_item(self, table: Table, item: CalcItem, measure: Measure) -> None:
        """Dry-compile a calculation item applied to a measure."""
        col = table.calc_name_column()
        if col is None:
            raise CompileError(f"calculation group '{table.name}' has no column for the item names")
        name = item.name.replace('"', '""')
        self.compile(Query([measure.name], filters=[f"'{table.name}'[{col.name}] = \"{name}\""]))
