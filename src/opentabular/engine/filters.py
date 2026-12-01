"""The filter context: CALCULATE arguments, removals, set filters, ALLSELECTED."""
from __future__ import annotations

from dataclasses import replace

from opentabular.dax import ast as A
from opentabular.engine.common import (
    _KNOWN_UNSUPPORTED,
    _TIME_FUNCS,
    ColKey,
    CompileError,
    Ctx,
    Filter,
    TableLeaf,
    TimeOp,
    UnsupportedError,
    _indent,
    _k,
    _Var,
)
from opentabular.model import Column, Measure


class FilterContextMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    # -- filter context --------------------------------------------------
    def _bool_filter(self, node: A.Node, env: dict[str, _Var]) -> Filter | None:
        """Turn a boolean expression over columns into a Filter."""
        expr = self._rowify(node, None, env, {})
        cols = frozenset(
            (_k(n.table), _k(n.column)) for n in A.walk(expr) if isinstance(n, A.ColumnRef)
        )
        if not cols:
            return None
        return Filter(cols, expr)

    def _remove(
        self,
        ctx: Ctx,
        tables: frozenset[str] = frozenset(),
        columns: frozenset[ColKey] = frozenset(),
        everything: bool = False,
        keep: frozenset[ColKey] = frozenset(),
    ) -> Ctx:
        def col_removed(key: ColKey) -> bool:
            if key in keep:
                return False
            return everything or key[0] in tables or key in columns

        group = tuple(
            i for i in ctx.group
            if not col_removed((_k(self.group_cols[i].table), _k(self.group_cols[i].name)))
        )
        filters = tuple(f for f in ctx.filters if not all(col_removed(c) for c in f.columns))
        new = replace(ctx, group=group, filters=filters)
        if ctx.calc is not None and (everything or ctx.calc[0] in tables
                                     or any(t == ctx.calc[0] for t, _ in columns)):
            new = replace(new, calc=None)
        if ctx.time_ops and ctx.time_col is not None:
            t = ctx.time_col[0]
            if everything or t in tables:
                if keep and any(c[0] == t for c in keep):
                    raise UnsupportedError("ALLEXCEPT on the date table inside time intelligence")
                new = replace(new, time_col=None, time_ops=())
            elif any(c[0] == t for c in columns):
                raise UnsupportedError(
                    "removing a filter from one date column inside time intelligence is not supported yet"
                )
        return new

    def _apply_filters(self, ctx: Ctx, fargs: tuple[A.Node, ...], env: dict[str, _Var],
                       stack: tuple[str, ...] = (), query_level: bool = False) -> Ctx:
        rm_tables: set[str] = set()
        rm_cols: set[ColKey] = set()
        rm_all = False
        keep: set[ColKey] = set()
        adds: list[Filter] = []
        time: list[tuple[ColKey, TimeOp]] = []
        userel: set[str] = set()
        selected: list[tuple[frozenset[str], frozenset[ColKey], bool]] = []

        def removal_targets(args: tuple[A.Node, ...], fn: str) -> None:
            nonlocal rm_all
            if not args:
                rm_all = True
                return
            for a in args:
                t = self._table_of(a)
                if t is not None:
                    rm_tables.update(self.model.expanded(t.name))
                elif isinstance(a, A.ColumnRef):
                    c = self._resolve_colref(a)
                    if isinstance(c, Measure):
                        raise CompileError(f"{fn} expects tables or columns")
                    rm_cols.add((_k(c.table), _k(c.name)))
                else:
                    raise CompileError(f"{fn} expects tables or columns")

        def add_bool(node: A.Node, override: bool) -> None:
            top = self._time_from_predicate(node)
            if top is not None:
                time.append(top)
                return
            flt = self._bool_filter(node, env)
            if flt is None:
                raise CompileError("a CALCULATE filter must reference a column")
            adds.append(flt)
            if override:
                rm_cols.update(flt.columns)

        def classify(arg: A.Node, override: bool) -> None:
            if isinstance(arg, A.Call):
                name = arg.name
                if name in ("ALL", "REMOVEFILTERS"):
                    removal_targets(arg.args, name)
                    return
                if name == "ALLSELECTED":
                    selected.append(self._removal_spec(arg.args, name))
                    return
                if name == "ALLEXCEPT":
                    if len(arg.args) < 2 or self._table_of(arg.args[0]) is None:
                        raise CompileError("ALLEXCEPT expects a table followed by columns to keep")
                    rm_tables.update(self.model.expanded(self._table_of(arg.args[0]).name))
                    for c in arg.args[1:]:
                        col = self._resolve_colref(c) if isinstance(c, A.ColumnRef) else None
                        if not isinstance(col, Column):
                            raise CompileError("ALLEXCEPT expects columns after the table")
                        keep.add((_k(col.table), _k(col.name)))
                    return
                if name == "KEEPFILTERS":
                    self._arity(arg, 1)
                    classify(arg.args[0], False)
                    return
                if name == "USERELATIONSHIP":
                    self._arity(arg, 2)
                    first, second = (self._resolve_colref(a) if isinstance(a, A.ColumnRef) else None
                                     for a in arg.args)
                    if not isinstance(first, Column) or not isinstance(second, Column):
                        raise CompileError("USERELATIONSHIP expects two columns")
                    rel = self.model.find_relationship((first.table, first.name), (second.table, second.name))
                    if rel is None:
                        raise CompileError(
                            f"no relationship between '{first.table}'[{first.name}] and "
                            f"'{second.table}'[{second.name}]"
                        )
                    userel.add(rel.name)
                    return
                if name == "DATESBETWEEN":
                    self._arity(arg, 3)
                    col = self._date_col(arg.args[0], name)
                    c = self.model.column(*col)
                    ref: A.Node = A.ColumnRef(c.table, c.name)
                    parts = []
                    for op, bound in ((">=", arg.args[1]), ("<=", arg.args[2])):
                        if isinstance(bound, A.Call) and bound.name == "BLANK":
                            continue
                        if not self._const_with(bound, env):
                            raise UnsupportedError("DATESBETWEEN needs fixed dates such as DATE(2024, 1, 1)")
                        parts.append(A.Binary(op, ref, self._inline_consts(bound, env)))
                    rm_tables.add(col[0])  # a date filter replaces the filters on the date table
                    if parts:
                        expr = parts[0] if len(parts) == 1 else A.Binary("&&", parts[0], parts[1])
                        adds.append(Filter(frozenset({col}), expr))
                    return
                if name == "TOPN":
                    if len(arg.args) not in (3, 4):
                        raise UnsupportedError("TOPN is supported as TOPN(n, table, order expression [, ASC|DESC])")
                    adds.append(self._set_filter(arg, ctx, env, stack, override, rm_cols, rm_tables))
                    return
                if name == "TREATAS":
                    if len(arg.args) < 2:
                        raise CompileError("TREATAS expects a table expression and one or more columns")
                    targets = [self._resolve_colref(a) if isinstance(a, A.ColumnRef) else None for a in arg.args[1:]]
                    columns = [t for t in targets if isinstance(t, Column)]
                    if len(columns) != len(targets):
                        raise CompileError("TREATAS expects columns after the table expression")
                    if isinstance(arg.args[0], A.SetLiteral) and len(columns) == 1:
                        add_bool(A.Binary("IN", A.ColumnRef(columns[0].table, columns[0].name), arg.args[0]), override)
                        return
                    adds.append(self._set_filter(arg.args[0], ctx, env, stack, override, rm_cols, rm_tables,
                                                 targets=columns))
                    return
                if name == "FILTER":
                    self._arity(arg, 2)
                    src, cond = arg.args
                    running = (isinstance(src, A.Call) and src.name == "ALL"
                               and self._time_from_predicate(cond) is not None)
                    if not running and (self._needs_transition(cond) or self._uses_aggregated_var(cond, env)):
                        # A condition on a measure: compute the set of rows that pass.
                        adds.append(self._set_filter(arg, ctx, env, stack, override, rm_cols, rm_tables))
                        return
                    if isinstance(src, A.Call) and src.name == "ALL":
                        # Running total: the date context must survive, because
                        # the time operation is anchored on it.
                        top = self._time_from_predicate(cond)
                        if top is not None:
                            time.append(top)
                            return
                        removal_targets(src.args, "ALL")
                        base = self._table_of(src.args[0]) if len(src.args) == 1 else None
                    elif isinstance(src, A.Call) and src.name in ("VALUES", "DISTINCT") and len(src.args) == 1:
                        base = self._table_of(src.args[0])
                    else:
                        base = self._table_of(src)
                        if base is None:
                            raise UnsupportedError("FILTER over this table expression is not supported yet")
                    expr = self._rowify(cond, _k(base.name) if base else None, env, {})
                    cols = frozenset(
                        (_k(n.table), _k(n.column)) for n in A.walk(expr) if isinstance(n, A.ColumnRef)
                    )
                    if not cols:
                        raise CompileError("the FILTER condition must reference a column")
                    adds.append(Filter(cols, expr))
                    return
                if name in _TIME_FUNCS:
                    time.append(self._time_op(arg))
                    return
                if name in _KNOWN_UNSUPPORTED:
                    raise UnsupportedError(f"{name} as a CALCULATE filter is not supported yet")
            add_bool(arg, override)

        for arg in fargs:
            classify(arg, True)

        new = self._remove(ctx, frozenset(rm_tables), frozenset(rm_cols), rm_all, frozenset(keep))
        for spec in selected:
            new = self._selected(new, *spec)
        if new.time_ops and new.time_col is not None and any(new.time_col[0] in f.tables for f in adds):
            raise UnsupportedError(
                "a filter on the date table inside time intelligence is not supported yet"
            )
        calc_adds = [] if query_level else [f for f in adds if self._is_calc_filter(f)]
        if calc_adds:
            tables = {t for f in calc_adds for t in f.tables}
            if len(tables) > 1:
                raise UnsupportedError("filters on more than one calculation group are not supported yet")
            table = self.model.table(next(iter(tables)))
            items = [i for i in table.calc_items or [] if all(self._static_eval(f.expr, table, i) for f in calc_adds)]
            if len(items) != 1:
                raise CompileError(f"the filter on '{table.name}' selects {len(items)} calculation items; "
                                   "CALCULATE needs exactly one")
            new = replace(new, calc=(_k(table.name), items[0].name))
            adds = [f for f in adds if f not in calc_adds]
        new = replace(new, filters=new.filters + tuple(f for f in adds if f not in new.filters))
        if userel:
            new = replace(new, userel=new.userel | frozenset(userel))
        for col, op in time:
            if any(col[0] in f.tables for f in adds):
                raise UnsupportedError(
                    "combining time intelligence with another date-table filter in one CALCULATE "
                    "is not supported yet"
                )
            new = self._apply_time(new, col, op)
        return new

    def _uses_aggregated_var(self, node: A.Node, env: dict[str, _Var]) -> bool:
        for n in A.walk(node):
            if isinstance(n, A.NameRef):
                var = env.get(_k(n.name))
                if var is not None and var.ast is None:
                    return True
        return False

    def _set_filter(
        self, node: A.Node, ctx: Ctx, env: dict[str, _Var], stack: tuple[str, ...], override: bool,
        rm_cols: set[ColKey], rm_tables: set[str], targets: list[Column] | None = None,
    ) -> Filter:
        """A CALCULATE filter that is a table computed from measures:
        FILTER(<rows>, <condition on measures>), TOPN(n, <rows>, <order>), or
        TREATAS(<rows>, <columns>). The rows are computed once per cell of the
        current context (a query block), and the filter keeps the rows of the
        data that appear in that cell's set."""
        top = None
        cond: A.Node | None = None
        node, _ = self._strip_added(node)
        src = node
        if isinstance(node, A.Call) and node.name == "TOPN":
            n = self._int_literal(node.args[0])
            if n is None or n < 1:
                raise UnsupportedError("TOPN needs a literal positive number of rows")
            asc = len(node.args) == 4 and self._is_ascending(node.args[3])
            top, src, order = (n, asc), node.args[1], node.args[2]
        elif isinstance(node, A.Call) and node.name == "FILTER" and targets is None:
            src, cond = node.args
        from_all = (isinstance(src, A.Call) and src.name in ("ALL", "ALLSELECTED"))
        exprs: list[A.Node] = [cond if cond is not None else A.Bool(True)]
        if top is not None:
            exprs.append(order)
        it = self._column_iter(src, ctx)
        if it is not None:
            cols, c0, ctx2 = it
            ident = cols
            table = None
        else:
            found = self._row_iter(src, ctx, exprs)
            if found is None:
                raise UnsupportedError("this table expression is not supported as a CALCULATE filter yet")
            cols, c0, ctx2, exprs, n_ident, table = found
            ident = cols[:n_ident]
        if c0 is not None:
            exprs = [A.Call("IF", (c0, exprs[0]))] + exprs[1:]
        if targets is not None and len(targets) != len(ident):
            raise CompileError("TREATAS needs as many columns as the table expression has")
        sql, keys, positions = self._nested_sql(cols, exprs, ctx2, env, stack)
        if top is not None:
            part = ", ".join(f'"q"."g{j}"' for j in range(len(keys)))
            sql = (
                f'SELECT * FROM (\n  SELECT "q".*, RANK() OVER ({"PARTITION BY " + part + " " if part else ""}'
                f'ORDER BY "q"."o" {"ASC" if top[1] else "DESC"} NULLS LAST) AS "rk"\n  FROM (\n'
                f'{_indent(sql, 4)}\n  ) AS "q"\n) AS "t" WHERE "t"."rk" <= {top[0]} AND "t"."v"'
            )
        else:
            sql = f'SELECT * FROM (\n{_indent(sql)}\n) AS "t" WHERE "t"."v"'
        name = self._register(TableLeaf(sql, keys))
        on = targets if targets is not None else ident
        pairs = tuple((A.ColumnRef(c.table, c.name), f"g{pos}") for c, pos in zip(on, positions))
        key_pairs = tuple((self._group_ref(i), f"g{j}") for j, i in enumerate(keys))
        colkeys = frozenset((_k(c.table), _k(c.name)) for c in on)
        if override:
            if targets is not None:
                rm_cols.update(colkeys)  # TREATAS replaces the filters on its target columns
            elif from_all:
                if table is not None:
                    rm_tables.update(self.model.expanded(table.name))
                else:
                    rm_cols.update(colkeys)
            # Over VALUES or the visible rows, the set is already within the
            # current filter, so replacing that filter equals keeping it.
        return Filter(colkeys, A.InSet(name, pairs, key_pairs))

    def _selected(self, ctx: Ctx, tables: frozenset[str], columns: frozenset[ColKey], everything: bool) -> Ctx:
        """ALLSELECTED: remove the filters and the grouping on the targets,
        then restore the query's own filters on them. A query here is like
        SUMMARIZECOLUMNS, whose filters are the selection."""
        if self.row_cols:
            raise UnsupportedError("ALLSELECTED inside an iterator is not supported yet")
        new = self._remove(ctx, tables, columns, everything)

        def covered(f: Filter) -> bool:
            return all(everything or t in tables or (t, c) in columns for t, c in f.columns)

        back = tuple(f for f in self.query_filters if covered(f) and f not in new.filters)
        return replace(new, filters=new.filters + back)

    def _removal_spec(self, args: tuple[A.Node, ...], fn: str) -> tuple[frozenset[str], frozenset[ColKey], bool]:
        if not args:
            return frozenset(), frozenset(), True
        tables: set[str] = set()
        cols: set[ColKey] = set()
        for a in args:
            t = self._table_of(a)
            if t is not None:
                tables.update(self.model.expanded(t.name))
                continue
            c = self._resolve_colref(a) if isinstance(a, A.ColumnRef) else None
            if not isinstance(c, Column):
                raise CompileError(f"{fn} expects tables or columns")
            cols.add((_k(c.table), _k(c.name)))
        return frozenset(tables), frozenset(cols), False

    def _strip_added(self, node: A.Node) -> tuple[A.Node, dict[str, A.Node]]:
        """Remove columns added with ADDCOLUMNS or SUMMARIZE(..., "name", expr)
        from a table expression. They are evaluated in the same row context as
        the iterator, so a reference [name] can be replaced by its expression."""
        if not isinstance(node, A.Call):
            return node, {}
        args = node.args
        if node.name == "ADDCOLUMNS" and len(args) >= 3 and len(args) % 2 == 1:
            inner, added = self._strip_added(args[0])
            for k in range(1, len(args), 2):
                if not isinstance(args[k], A.Str):
                    raise CompileError("ADDCOLUMNS expects \"Name\", <expression> pairs")
                added[_k(args[k].value)] = self._subst(args[k + 1], added)
            return inner, added
        if node.name == "SUMMARIZE":
            first = next((k for k, a in enumerate(args) if isinstance(a, A.Str)), None)
            if first is None:
                return node, {}
            rest = args[first:]
            if len(rest) % 2:
                raise CompileError("SUMMARIZE expects \"Name\", <expression> pairs after the columns")
            return A.Call("SUMMARIZE", args[:first]), {
                _k(rest[k].value): rest[k + 1] for k in range(0, len(rest), 2)}
        if node.name == "FILTER" and len(args) == 2:
            inner, added = self._strip_added(args[0])
            return A.Call("FILTER", (inner, self._subst(args[1], added))), added
        if node.name == "TOPN" and len(args) >= 3:
            inner, added = self._strip_added(args[1])
            return A.Call("TOPN", (args[0], inner, self._subst(args[2], added)) + args[3:]), added
        return node, {}

    def _subst(self, node: A.Node, added: dict[str, A.Node]) -> A.Node:
        if not added:
            return node
        rec = lambda n: self._subst(n, added)  # noqa: E731
        if isinstance(node, A.BareRef) and _k(node.name) in added:
            return added[_k(node.name)]
        if isinstance(node, A.Call):
            return A.Call(node.name, tuple(rec(a) for a in node.args))
        if isinstance(node, A.Unary):
            return A.Unary(node.op, rec(node.operand))
        if isinstance(node, A.Binary):
            return A.Binary(node.op, rec(node.left), rec(node.right))
        if isinstance(node, A.SetLiteral):
            return A.SetLiteral(tuple(rec(a) for a in node.items))
        if isinstance(node, A.VarBlock):
            return A.VarBlock(tuple((n, rec(e)) for n, e in node.vars), rec(node.body))
        return node
