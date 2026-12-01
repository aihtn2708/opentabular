"""Leaves: one aggregate over one base table under one context, compiled to a
grouped SELECT joined to the dimensions it needs."""
from __future__ import annotations

from opentabular.dax import ast as A
from opentabular.engine.common import (
    Ctx,
    Filter,
    Leaf,
    NestedLeaf,
    TableLeaf,
    UnsupportedError,
    _indent,
    _k,
)


class LeavesMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    # -- leaves ----------------------------------------------------------
    def _group_index(self, ref: A.ColumnRef) -> int | None:
        key = (_k(ref.table), _k(ref.column))
        for i, c in enumerate(self.group_cols):
            if (_k(c.table), _k(c.name)) == key:
                return i
        return None

    def _leaf(self, agg: str, base: str, expr: A.Node | None, row_filters: tuple[A.Node, ...], ctx: Ctx,
              params: tuple = ()) -> str:
        if self.model.table(base).is_calc_group:
            raise UnsupportedError(f"aggregating over the calculation group '{self.model.table(base).name}' "
                                   "is not supported")
        reach = self.model.paths_from(base, ctx.userel)
        group = [i for i in ctx.group if _k(self.group_cols[i].table) in reach]
        filters = tuple(f for f in ctx.filters if all(t in reach for t in f.tables))
        via: list[int] = []
        for f in filters:
            if isinstance(f.expr, A.InSet):
                for ref, _ in f.expr.keys:
                    i = self._group_index(ref)
                    if i is None:
                        raise UnsupportedError(
                            "a filter computed from measures cannot be used where its grouping column "
                            f"'{ref.table}'[{ref.column}] is no longer part of the query"
                        )
                    if i not in group and i not in via:
                        via.append(i)  # the value comes from the set, not from the row
        time_col, time_ops = ctx.time_col, ctx.time_ops
        if not time_ops or time_col is None or time_col[0] not in reach:
            time_col, time_ops = None, ()
        leaf = Leaf(agg, base, expr, row_filters,
                    Ctx(tuple(sorted(group + via)), filters, time_col, time_ops, userel=ctx.userel),
                    params, tuple(sorted(via)))
        return f'"{self._register(leaf)}"."v"'

    def _source(self, base: str, tables: set[str], userel: frozenset[str] = frozenset()) -> tuple[list[str], list[str]]:
        """FROM clause for `base` joined (many-to-one) to the given tables,
        plus the row-level security conditions that apply. Security filters
        are added for every secured table the base reaches, whether or not
        the query mentions it, so no CALCULATE can remove them."""
        d, model = self.d, self.model
        paths = model.paths_from(base, userel)
        need: list[str] = []

        def add(table_key: str) -> None:
            for rel in paths.get(table_key, []):
                k = _k(rel.to_table)
                if k not in need:
                    need.append(k)

        for tk in sorted(tables):  # a stable join order, so the same query gives the same SQL
            add(tk)
        where: list[str] = []
        for tk, pred in self.security.items():
            if tk in paths:
                add(tk)
                for t2 in sorted(self._expr_tables(pred)):
                    add(t2)
                where.append(self._row_sql(pred))
        t0 = model.table(base)
        lines = [f"FROM {self.relation_for(t0)} AS {d.quote(t0.name)}"]
        joined: set[str] = set()
        for tk in need:
            for rel in paths[tk]:
                k = _k(rel.to_table)
                if k in joined:
                    continue
                joined.add(k)
                t = model.table(rel.to_table)
                lines.append(
                    f"LEFT JOIN {self.relation_for(t)} AS {d.quote(t.name)} "
                    f"ON {self._colsql(rel.from_table, rel.from_column)} = "
                    f"{self._colsql(rel.to_table, rel.to_column)}"
                )
        return lines, where

    def _group_ref(self, i: int) -> A.ColumnRef:
        col = self.group_cols[i]
        return A.ColumnRef(col.table, col.name)

    def _nested_leaf_sql(self, leaf: NestedLeaf) -> tuple[str, tuple[int, ...]]:
        if leaf.weighted:
            w = 'CASE WHEN "n"."v" IS NOT NULL THEN "n"."w" END'
            agg = {
                "SUM": 'SUM("n"."v" * "n"."w")', "AVG": f'SUM("n"."v" * "n"."w") / SUM({w})',
                "MIN": 'MIN("n"."v")', "MAX": 'MAX("n"."v")', "COUNT": f"NULLIF(SUM({w}), 0)",
            }.get(leaf.agg)
            if agg is None:
                raise UnsupportedError("this aggregation over the rows of a table without a key is not supported")
        elif leaf.agg == "CONCAT":
            sep, by, desc = leaf.params
            order = f'"n"."{by}"' if by else '"n"."v"'
            agg = (f'STRING_AGG(CAST("n"."v" AS VARCHAR), {sep} '
                   f'ORDER BY {order} {"DESC" if desc else "ASC"}, "n"."v")')
        else:
            agg = {
                "SUM": 'SUM("n"."v")', "AVG": 'AVG("n"."v")', "MIN": 'MIN("n"."v")',
                "MAX": 'MAX("n"."v")', "COUNT": 'NULLIF(COUNT("n"."v"), 0)',
            }[leaf.agg]
        keys = [f'"g{j}"' for j in range(len(leaf.keys))]
        inner = leaf.sql
        if leaf.top is not None:
            part = f"PARTITION BY {', '.join(keys)} " if keys else ""
            direction = "ASC" if leaf.top_asc else "DESC"
            inner = (
                f'SELECT * FROM (\n  SELECT "q".*, RANK() OVER ({part}ORDER BY "o" {direction} NULLS LAST) AS "rk"'
                f'\n  FROM (\n{_indent(leaf.sql, 4)}\n  ) AS "q"\n) AS "q2" WHERE "rk" <= {leaf.top}'
            )
        select = [f'"n"."g{j}" AS "g{i}"' for j, i in enumerate(leaf.keys)] + [f'{agg} AS "v"']
        sql = "SELECT " + ", ".join(select) + f'\nFROM (\n{_indent(inner)}\n) AS "n"'
        if leaf.keys:
            sql += "\nGROUP BY " + ", ".join(f'"n"."g{j}"' for j in range(len(leaf.keys)))
        return sql, leaf.keys

    def _leaf_sql(self, leaf: Leaf | NestedLeaf | TableLeaf) -> tuple[str, tuple[int, ...]]:
        if isinstance(leaf, TableLeaf):
            return leaf.sql, leaf.keys
        if isinstance(leaf, NestedLeaf):
            return self._nested_leaf_sql(leaf)
        ctx = leaf.ctx
        time_t = ctx.time_col[0] if ctx.time_col else None

        tables = self._expr_tables(leaf.expr)
        sets = [f.expr for f in ctx.filters if isinstance(f.expr, A.InSet)]
        set_alias = {id(fs): f"fs{n}" for n, fs in enumerate(sets)}
        via_expr: dict[int, str] = {}
        for fs in sets:
            for ref, col in fs.keys:
                i = self._group_index(ref)
                if i in leaf.via and i not in via_expr:
                    via_expr[i] = f'"{set_alias[id(fs)]}"."{col}"'

        where: list[str] = []
        ctx_filters: list[Filter] = []
        for f in ctx.filters:
            if isinstance(f.expr, A.InSet):
                if time_t is not None and f.tables == {time_t}:
                    raise UnsupportedError(
                        "a filter computed from measures on the date table inside time intelligence "
                        "is not supported yet")
                tables |= self._expr_tables(A.InSet("", f.expr.targets))
                continue
            if time_t is not None and f.tables == {time_t}:
                ctx_filters.append(f)
                continue
            tables |= self._expr_tables(f.expr)
            where.append(self._row_sql(f.expr))
        for rf in leaf.row_filters:
            tables |= self._expr_tables(rf)
            where.append(self._row_sql(rf))

        select: list[str] = []
        group_by: list[str] = []
        ctx_group: list[int] = []
        group_expr: dict[int, str] = {}
        for i in ctx.group:
            ref = self._group_ref(i)
            if i in via_expr:
                expr = via_expr[i]
            elif time_t is not None and _k(ref.table) == time_t:
                ctx_group.append(i)
                expr = f'"dctx"."g{i}"'
            else:
                tables |= self._expr_tables(ref)
                expr = self._row_sql(ref)
            group_expr[i] = expr
            select.append(f'{expr} AS "g{i}"')
            group_by.append(expr)
        if time_t is not None:
            tables.add(time_t)

        from_, secured = self._source(leaf.base, tables, ctx.userel)
        where = secured + where
        if time_t is not None:
            from_.append(self._time_join(leaf, ctx_filters, ctx_group))
        for fs in sets:
            alias = set_alias[id(fs)]
            conds = [self.d.null_safe_eq(f'"{alias}"."{col}"', self._row_sql(ref)) for ref, col in fs.targets]
            for ref, col in fs.keys:
                i = self._group_index(ref)
                assert i is not None, "a set's keys are grouped columns"
                if i not in leaf.via:  # the cell's value of this column is known: match it
                    conds.append(self.d.null_safe_eq(f'"{alias}"."{col}"', group_expr[i]))
                elif via_expr[i] != f'"{alias}"."{col}"':  # a second set keyed on the same column
                    conds.append(self.d.null_safe_eq(f'"{alias}"."{col}"', via_expr[i]))
            from_.append(f'JOIN "{fs.source}" AS "{alias}" ON ' + (" AND ".join(conds) or "TRUE"))

        x = self._row_sql(leaf.expr) if leaf.expr is not None else None
        agg = {
            "SUM": f"SUM({x})",
            "AVG": f"AVG({x})",
            "MIN": f"MIN({x})",
            "MAX": f"MAX({x})",
            "COUNT": f"NULLIF(COUNT({x}), 0)",
            "DCOUNT": f"NULLIF(COUNT(DISTINCT {x}) + MAX(CASE WHEN {x} IS NULL THEN 1 ELSE 0 END), 0)",
            "DCOUNT_NB": f"NULLIF(COUNT(DISTINCT {x}), 0)",
            "COUNTROWS": "NULLIF(COUNT(*), 0)",
            "ONEVALUE": f"CASE WHEN COUNT(DISTINCT {x}) = 1 THEN MIN({x}) END",
            "CONCAT": (f"STRING_AGG(CAST({x} AS VARCHAR), {leaf.params[0]} ORDER BY CAST({x} AS VARCHAR))"
                       if leaf.params else ""),
            "HASONE": f"(COUNT(DISTINCT {x}) = 1)",
        }[leaf.agg]
        select.append(f'{agg} AS "v"')

        parts = ["SELECT " + ", ".join(select)] + from_
        if where:
            parts.append("WHERE " + " AND ".join(where))
        if group_by:
            parts.append("GROUP BY " + ", ".join(group_by))
        return "\n".join(parts), ctx.group
