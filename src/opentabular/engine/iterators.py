"""Iterators and level of detail: SUMX and friends over columns and rows, RANKX,
CONCATENATEX, and the nested queries that context transition needs."""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from opentabular.dax import ast as A
from opentabular.engine.common import (
    _AGG_FUNCS,
    CompileError,
    Ctx,
    NestedLeaf,
    TableLeaf,
    UnsupportedError,
    _k,
    _Var,
)
from opentabular.model import Column, Table

if TYPE_CHECKING:
    from opentabular.engine.compiler import QueryCompiler


class IteratorsMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    # -- iterating the values of columns (level of detail) ---------------
    def _transition(self, ctx: Ctx) -> Ctx:
        """Context transition: the iterated columns start to filter."""
        if not ctx.rowctx:
            return ctx
        return replace(ctx, group=tuple(sorted(set(ctx.group) | self.row_cols)), rowctx=False)

    def _column_iter(self, node: A.Node, ctx: Ctx) -> tuple[list[Column], A.Node | None, Ctx] | None:
        """Recognise an iterator source made of column values:
        VALUES(col), DISTINCT(col), ALL(col, ...), SUMMARIZE(table, col, ...),
        optionally wrapped in FILTER(..., condition)."""
        if not isinstance(node, A.Call):
            return None
        if node.name == "FILTER" and len(node.args) == 2:
            inner = self._column_iter(node.args[0], ctx)
            if inner is None:
                return None
            cols, cond, ctx = inner
            return cols, node.args[1] if cond is None else A.Binary("&&", cond, node.args[1]), ctx

        def columns(args: tuple[A.Node, ...]) -> list[Column] | None:
            out = []
            for a in args:
                target = self._resolve_colref(a) if isinstance(a, A.ColumnRef) else None
                if not isinstance(target, Column):
                    return None
                out.append(target)
            return out or None

        if node.name in ("VALUES", "DISTINCT") and len(node.args) == 1:
            listed = columns(node.args)
            return (listed, None, ctx) if listed else None
        if node.name in ("ALL", "ALLSELECTED") and node.args:
            listed = columns(node.args)
            if not listed:
                return None
            keys = frozenset((_k(c.table), _k(c.name)) for c in listed)
            if node.name == "ALLSELECTED":
                return listed, None, self._selected(ctx, frozenset(), keys, False)
            return listed, None, self._remove(ctx, columns=keys)
        if node.name == "CROSSJOIN" and len(node.args) >= 2:
            cols_all: list[Column] = []
            cond_all: A.Node | None = None
            for part in node.args:
                got = self._column_iter(part, ctx)
                if got is None:
                    return None
                part_cols, part_cond, ctx = got
                cols_all += part_cols
                if part_cond is not None:
                    cond_all = part_cond if cond_all is None else A.Binary("&&", cond_all, part_cond)
            return cols_all, cond_all, ctx
        if node.name == "SUMMARIZE" and len(node.args) >= 2:
            table = self._table_of(node.args[0])
            listed = columns(node.args[1:])
            if table is None or not listed:
                return None
            # Only combinations that exist in the table are iterated.
            exists = A.Binary(
                ">", A.Call("CALCULATE", (A.Call("COUNTROWS", (A.TableRef(table.name),)),)), A.Num("0")
            )
            return listed, exists, ctx
        return None

    def _needs_transition(self, node: A.Node) -> bool:
        """True if evaluating `node` per row needs context transition."""
        for n in A.walk(node):
            if isinstance(n, A.BareRef) and self._find_measure(n.name) is not None:
                return True
            if isinstance(n, A.ColumnRef) and self.model.has_table(n.table) \
                    and self.model.table(n.table).column(n.column) is None \
                    and self._find_measure(n.column) is not None:
                return True
            if isinstance(n, A.Call) and n.name in _AGG_FUNCS:
                return True
        return False

    def _qualify(self, node: A.Node, table: Table) -> A.Node:
        """Turn [Column] into Table[Column] and drop RELATED, for a row of `table`."""
        q = lambda n: self._qualify(n, table)  # noqa: E731
        if isinstance(node, A.BareRef):
            col = table.column(node.name)
            if self._find_measure(node.name) is None and col is not None:
                return A.ColumnRef(table.name, col.name)
            return node
        if isinstance(node, A.Call):
            if node.name == "RELATED" and len(node.args) == 1:
                return q(node.args[0])
            return A.Call(node.name, tuple(q(a) for a in node.args))
        if isinstance(node, A.Unary):
            return A.Unary(node.op, q(node.operand))
        if isinstance(node, A.Binary):
            return A.Binary(node.op, q(node.left), q(node.right))
        if isinstance(node, A.SetLiteral):
            return A.SetLiteral(tuple(q(a) for a in node.items))
        if isinstance(node, A.VarBlock):
            return A.VarBlock(tuple((n, q(e)) for n, e in node.vars), q(node.body))
        return node

    def _row_iter(
        self, src: A.Node, ctx: Ctx, exprs: list[A.Node],
    ) -> tuple[list[Column], A.Node | None, Ctx, list[A.Node], int, Table] | None:
        """Iterate the rows of a table (optionally filtered) with context
        transition. A row is identified by the table's key column, so the
        rows are the values of the key plus the columns the expressions read.
        A table without a key (a fact table) is identified by all of its
        columns, as DAX does: identical rows are one group, and the caller
        weights the group by its number of rows. Also returns how many of the
        leading columns identify a row, and the table."""
        conds: list[A.Node] = []
        node = src
        while isinstance(node, A.Call) and node.name == "FILTER" and len(node.args) == 2:
            conds.append(node.args[1])
            node = node.args[0]
        remove = selected = False
        if isinstance(node, A.Call) and node.name in ("ALL", "ALLSELECTED", "VALUES", "DISTINCT") \
                and len(node.args) == 1:
            remove, selected = node.name == "ALL", node.name == "ALLSELECTED"
            node = node.args[0]
        table = self._table_of(node)
        if table is None:
            return None
        key = self.model.key_column(table.name)
        if key is not None:
            ident = [key]
        else:
            ident = [c for c in table.columns.values() if c.expression is None]
            if not ident:
                raise UnsupportedError(f"'{table.name}' has no columns to iterate")
        if remove:
            ctx = self._remove(ctx, tables=self.model.expanded(table.name))
        if selected:
            ctx = self._selected(ctx, self.model.expanded(table.name), frozenset(), False)
        reach = self.model.paths_from(table.name)
        exprs = [self._qualify(e, table) for e in exprs]
        conds = [self._qualify(c, table) for c in conds]
        cols = list(ident)
        seen = {(_k(c.table), _k(c.name)) for c in ident}
        for e in exprs + conds:
            for n in A.walk(e):
                if isinstance(n, A.ColumnRef) and self.model.has_table(n.table) and _k(n.table) in reach:
                    col = self.model.table(n.table).column(n.column)
                    if col is not None and (_k(col.table), _k(col.name)) not in seen:
                        seen.add((_k(col.table), _k(col.name)))
                        cols.append(col)
        cond = None
        for c in conds:
            cond = c if cond is None else A.Binary("&&", cond, c)
        return cols, cond, ctx, exprs, len(ident), table

    def _iter_plan(self, src: A.Node, ctx: Ctx, expr: A.Node, env: dict[str, _Var] | None = None,
                   extra: list[A.Node] | None = None, force: bool = False) -> dict | None:
        """Decide whether an iterator needs an inner query. Returns None when
        the plain row-by-row path (no measures involved) is enough."""
        src, added = self._strip_added(src)
        expr = self._subst(expr, added)
        extra = [self._subst(e, added) for e in (extra or [])]
        top = None
        order: A.Node | None = None
        if isinstance(src, A.Call) and src.name == "TOPN":
            if len(src.args) not in (3, 4):
                raise UnsupportedError("TOPN is supported as TOPN(n, table, order expression [, ASC|DESC])")
            n = self._int_literal(src.args[0])
            if n is None or n < 1:
                raise UnsupportedError("TOPN needs a literal positive number of rows")
            order = src.args[2]
            asc = len(src.args) == 4 and self._is_ascending(src.args[3])
            top, src = (n, asc), src.args[1]
        exprs = [expr] + ([order] if order is not None else []) + extra
        it = self._column_iter(src, ctx)
        if it is not None:
            cols, cond, ctx2 = it
        else:
            probe = src
            conds = []
            while isinstance(probe, A.Call) and probe.name == "FILTER" and len(probe.args) == 2:
                conds.append(probe.args[1])
                probe = probe.args[0]
            if top is None and not force and not any(
                self._needs_transition(e) or self._uses_aggregated_var(e, env or {}) for e in exprs + conds
            ):
                return None
            found = self._row_iter(src, ctx, exprs)
            if found is None:
                if top is not None:
                    raise UnsupportedError("TOPN over this table expression is not supported yet")
                return None
            cols, cond, ctx2, exprs, _, table = found
            if self.model.key_column(table.name) is None:
                if top is not None:
                    raise UnsupportedError(
                        f"TOPN over the rows of '{table.name}', which has no key column, is not supported")
                # Identical rows form one group: count them, to weight the group.
                weight = A.Call("CALCULATE", (A.Call("COUNTROWS", (A.TableRef(table.name),)),))
                if len(exprs) == 1:
                    exprs = exprs + [A.Num("0")]  # keeps the weight in the third column
                exprs = exprs + [weight]
                weighted = True
            else:
                weighted = False
            if cond is not None:
                exprs = [A.Call("IF", (cond, e)) for e in exprs]
            return {"cols": cols, "exprs": exprs, "ctx": ctx2, "top": top, "weighted": weighted}
        if cond is not None:
            exprs = [A.Call("IF", (cond, e)) for e in exprs]
        return {"cols": cols, "exprs": exprs, "ctx": ctx2, "top": top, "weighted": False}

    @staticmethod
    def _is_ascending(node: A.Node) -> bool:
        if isinstance(node, A.NameRef):
            return node.name.upper() == "ASC"
        if isinstance(node, A.Bool):
            return node.value
        return isinstance(node, A.Num) and node.text not in ("0", "0.0")

    def _nested_sql(
        self, iter_cols: list[Column], exprs: list[A.Node], ctx: Ctx,
        env: dict[str, _Var], stack: tuple[str, ...],
    ) -> tuple[str, tuple[int, ...], list[int]]:
        """SQL of an inner query grouped by the outer keys plus the iterated
        columns. Its columns are g0..gN (outer keys first), then one column
        per expression, named v, o, w. Also returns, per iterated column, the
        index of its g column."""
        if ctx.rowctx:
            raise UnsupportedError("an iterator nested inside another column iterator is not supported yet")
        if ctx.time_ops and ctx.time_col is not None and any(
            _k(c.table) == ctx.time_col[0] for c in iter_cols
        ):
            raise UnsupportedError(
                "iterating date-table columns inside time intelligence is not supported yet"
            )
        cols = [self.group_cols[i] for i in ctx.group]
        n_outer = len(cols)
        row_cols: set[int] = set()
        positions: list[int] = []
        for c in iter_cols:
            key = (_k(c.table), _k(c.name))
            pos = next((j for j, a in enumerate(cols) if (_k(a.table), _k(a.name)) == key), None)
            if pos is None:
                cols.append(c)
                pos = len(cols) - 1
            row_cols.add(pos)
            positions.append(pos)

        sub = self._child()
        sub.group_cols = cols
        sub.row_cols = frozenset(row_cols)
        sub.query_filters = ctx.filters
        sub_ctx = Ctx(tuple(range(n_outer)), ctx.filters, ctx.time_col, ctx.time_ops,
                      rowctx=True, userel=ctx.userel, calc=ctx.calc)
        env_sub = sub._import_vars(exprs, env, self, ctx, stack)
        values = [sub._scalar(e, sub_ctx, env_sub, stack) for e in exprs]
        ctes, from_ = sub._core()
        select = [f'"s"."g{j}" AS "g{j}"' for j in range(len(cols))]
        select += [f'{v} AS "{name}"' for v, name in zip(values, ("v", "o", "w"))]
        sql = ("WITH " + ",\n".join(ctes) + "\n" if ctes else "") + "SELECT " + ", ".join(select)
        return sql + "\n" + "\n".join(from_), ctx.group, positions

    def _import_vars(self, exprs: list[A.Node], env: dict[str, _Var], outer: QueryCompiler,
                     outer_ctx: Ctx, stack: tuple[str, ...]) -> dict[str, _Var]:
        """The variables an inner query (this compiler) can use. A variable
        that holds an aggregated value is evaluated again inside the inner
        query, once per cell of the context where it was defined, so that
        it can be read on every inner row."""
        out = {k: v for k, v in env.items() if v.ast is not None}
        wanted = {_k(n.name) for e in exprs for n in A.walk(e) if isinstance(n, A.NameRef)}
        for name in wanted:
            var = env.get(name)
            if var is None or var.ast is not None:
                continue
            if var.ctx is None or var.node is None or var.ctx.rowctx:
                raise UnsupportedError(f"variable '{name}' cannot be used inside this iterator yet")
            group = []
            for i in var.ctx.group:
                if i not in outer_ctx.group:
                    raise UnsupportedError(
                        f"variable '{name}' depends on '{outer.group_cols[i].table}'[{outer.group_cols[i].name}], "
                        "which the iterator no longer sees"
                    )
                group.append(outer_ctx.group.index(i))
            ctx = Ctx(tuple(group), var.ctx.filters, var.ctx.time_col, var.ctx.time_ops, userel=var.ctx.userel,
                      calc=var.ctx.calc)
            inner_env = self._import_vars([var.node], var.env or {}, outer, outer_ctx, stack)
            out[name] = _Var(self._scalar(var.node, ctx, inner_env, stack), None, var.node, ctx, inner_env)
        return out

    def _nested(self, agg: str, plan: dict, env: dict[str, _Var], stack: tuple[str, ...]) -> str:
        """Compile `AGGX(<rows>, expr)` as an aggregate over an inner query."""
        sql, keys, _ = self._nested_sql(plan["cols"], plan["exprs"], plan["ctx"], env, stack)
        top = plan["top"]
        leaf = NestedLeaf(agg, sql, keys, top[0] if top else None, bool(top and top[1]),
                          plan.get("weighted", False), plan.get("params", ()))
        return f'"{self._register(leaf)}"."v"'

    def _concatenatex(self, node: A.Call, ctx: Ctx, env: dict[str, _Var], stack: tuple[str, ...]) -> str:
        """CONCATENATEX(table, expr [, delimiter [, order expr [, ASC|DESC]]])."""
        if not 2 <= len(node.args) <= 5:
            raise CompileError("CONCATENATEX takes 2 to 5 arguments")
        sep = node.args[2] if len(node.args) > 2 else A.Str("")
        if isinstance(sep, A.Call) and sep.name == "BLANK":
            sep = A.Str("")
        if not self._const_with(sep, env):
            raise UnsupportedError("CONCATENATEX needs a fixed delimiter")
        sep_sql = self._pure(self._inline_consts(sep, env), lambda n: self._scalar(n, ctx, env, stack))
        order = node.args[3] if len(node.args) > 3 else None
        desc = len(node.args) > 4 and not self._is_ascending(node.args[4])
        plan = self._iter_plan(node.args[0], ctx, node.args[1], env, [order] if order is not None else None,
                               force=order is not None)
        if plan is not None:
            # The order expression follows TOPN's own order column when there is one.
            by = None if order is None else ("w" if plan["top"] else "o")
            plan["params"] = (sep_sql, by, desc)
            return self._nested("CONCAT", plan, env, stack)
        base, row_filters, ctx2 = self._table_arg(node.args[0], ctx, env)
        expr = self._rowify(node.args[1], base, env, {})
        return self._leaf("CONCAT", base, expr, row_filters, ctx2, (sep_sql,))

    def _rankx(self, node: A.Call, ctx: Ctx, env: dict[str, _Var], stack: tuple[str, ...]) -> str:
        """RANKX(table, expr [, value [, order [, ties]]]): one plus the number
        of rows of `table` whose expr beats the current value."""
        if not 2 <= len(node.args) <= 5:
            raise CompileError("RANKX takes 2 to 5 arguments")
        args = list(node.args) + [A.Call("BLANK", ())] * (5 - len(node.args))
        args[0], added = self._strip_added(args[0])
        args[1] = self._subst(args[1], added)
        blank = lambda n: isinstance(n, A.Call) and n.name == "BLANK"  # noqa: E731
        it = self._column_iter(args[0], ctx)
        if it is not None:
            cols, cond, ctx2 = it
            expr = args[1]
        else:
            found = self._row_iter(args[0], ctx, [args[1]])
            if found is None:
                raise UnsupportedError("RANKX over this table expression is not supported yet")
            cols, cond, ctx2, (expr,), _, table = found
            if self.model.key_column(table.name) is None:
                raise UnsupportedError(
                    f"RANKX over the rows of '{table.name}', which has no key column, is not supported")
        if cond is not None:
            expr = A.Call("IF", (cond, expr))
        sql, keys, _ = self._nested_sql(cols, [expr], ctx2, env, stack)
        idx = self._register(TableLeaf(sql, keys))
        value = self._scalar(args[1] if blank(args[2]) else args[2], ctx, env, stack)
        asc = not blank(args[3]) and self._is_ascending(args[3])
        dense = isinstance(args[4], A.NameRef) and args[4].name.upper() == "DENSE"
        match = "".join(
            self.d.null_safe_eq(f'"n"."g{j}"', f'"s"."g{i}"') + " AND " for j, i in enumerate(keys)
        )
        count = 'COUNT(DISTINCT "n"."v")' if dense else "COUNT(*)"
        return (
            f"(CASE WHEN {value} IS NULL THEN NULL ELSE "
            f'(SELECT {count} + 1 FROM "{idx}" AS "n" WHERE {match}"n"."v" {"<" if asc else ">"} {value}) END)'
        )

    # -- table arguments (iterators) -------------------------------------
    def _table_arg(self, node: A.Node, ctx: Ctx, env: dict[str, _Var]) -> tuple[str, tuple[A.Node, ...], Ctx]:
        table = self._table_of(node)
        if table is not None:
            return _k(table.name), (), ctx
        if isinstance(node, A.Call):
            if node.name == "FILTER":
                self._arity(node, 2)
                base, rf, c = self._table_arg(node.args[0], ctx, env)
                return base, rf + (self._rowify(node.args[1], base, env, {}),), c
            if node.name in ("ALL", "VALUES", "DISTINCT") and len(node.args) == 1:
                inner = self._table_of(node.args[0])
                if inner is not None:
                    if node.name == "ALL":
                        ctx = self._remove(ctx, tables=self.model.expanded(inner.name))
                    return _k(inner.name), (), ctx
                raise UnsupportedError(
                    f"iterating over {node.name}(<column>) needs context transition, which is not supported yet"
                )
            if node.name == "CALCULATETABLE" and node.args:
                return self._table_arg(node.args[0], self._apply_filters(ctx, node.args[1:], env), env)
            raise UnsupportedError(f"table expression {node.name}(...) is not supported as an iterator source")
        raise CompileError("expected a table")
