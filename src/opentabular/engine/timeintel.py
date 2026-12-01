"""Time intelligence: date functions as filter-context operations, and the join
that maps fact dates onto the dates of the outer context."""
from __future__ import annotations

from dataclasses import replace

from opentabular.dax import ast as A
from opentabular.engine.common import (
    _BOUNDARY_FUNCS,
    _PERIOD_FUNCS,
    _UNITS,
    ColKey,
    CompileError,
    Ctx,
    Filter,
    Leaf,
    TimeOp,
    UnsupportedError,
    _k,
)
from opentabular.model import Measure


class TimeIntelligenceMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    def _date_col(self, node: A.Node, fn: str) -> ColKey:
        if not isinstance(node, A.ColumnRef):
            raise CompileError(f"{fn} expects a date column such as 'Date'[Date]")
        col = self._resolve_colref(node)
        if isinstance(col, Measure):
            raise CompileError(f"{fn} expects a date column")
        return (_k(col.table), _k(col.name))

    @staticmethod
    def _int_literal(node: A.Node) -> int | None:
        sign = 1
        while isinstance(node, A.Unary) and node.op in "+-":
            sign *= -1 if node.op == "-" else 1
            node = node.operand
        if isinstance(node, A.Num) and node.text.isdigit():
            return sign * int(node.text)
        return None

    def _unit(self, node: A.Node, fn: str) -> str:
        if isinstance(node, A.NameRef) and node.name.upper() in _UNITS:
            return node.name.upper()
        raise CompileError(f"{fn}: expected an interval of YEAR, QUARTER, MONTH or DAY")

    def _time_op(self, call: A.Call) -> tuple[ColKey, TimeOp]:
        name, args = call.name, call.args
        if name == "SAMEPERIODLASTYEAR":
            self._arity(call, 1)
            return self._date_col(args[0], name), TimeOp("shift", -1, "YEAR")
        if name == "DATEADD":
            self._arity(call, 3)
            n = self._int_literal(args[1])
            if n is None:
                raise UnsupportedError("DATEADD needs a literal number of intervals")
            return self._date_col(args[0], name), TimeOp("shift", n, self._unit(args[2], name))
        if name in ("DATESYTD", "DATESQTD", "DATESMTD"):
            if len(args) != 1:
                raise UnsupportedError(f"{name} with a custom year end is not supported yet")
            unit = {"Y": "YEAR", "Q": "QUARTER", "M": "MONTH"}[name[5]]
            return self._date_col(args[0], name), TimeOp("todate", 0, unit)
        if name == "DATESINPERIOD":
            self._arity(call, 4)
            col = self._date_col(args[0], name)
            anchor = args[1]
            ok = (
                isinstance(anchor, A.Call) and anchor.name in ("MAX", "LASTDATE") and len(anchor.args) == 1
                and isinstance(anchor.args[0], A.ColumnRef) and self._date_col(anchor.args[0], name) == col
            )
            n = self._int_literal(args[2])
            if not ok or n is None or n >= 0:
                raise UnsupportedError(
                    "DATESINPERIOD is supported as DATESINPERIOD(dates, MAX(dates), -N, <interval>)"
                )
            return col, TimeOp("window", n, self._unit(args[3], name))
        if name in _PERIOD_FUNCS:
            self._arity(call, 1)
            kind, unit = _PERIOD_FUNCS[name]
            return self._date_col(args[0], name), TimeOp(kind, 0, unit)
        if name in _BOUNDARY_FUNCS:
            self._arity(call, 1)
            kind, unit = _BOUNDARY_FUNCS[name]
            return self._date_col(args[0], name), TimeOp(kind, 0, unit)
        if name == "PARALLELPERIOD":
            self._arity(call, 3)
            n = self._int_literal(args[1])
            if n is None:
                raise UnsupportedError("PARALLELPERIOD needs a literal number of intervals")
            return self._date_col(args[0], name), TimeOp("parallel", n, self._unit(args[2], name))
        raise UnsupportedError(f"{name} is not supported yet")

    def _time_from_predicate(self, node: A.Node) -> tuple[ColKey, TimeOp] | None:
        """Recognise the running-total idiom `Date[Date] <= MAX(Date[Date])`."""
        if isinstance(node, A.Binary) and node.op == "<=" and isinstance(node.left, A.ColumnRef):
            r = node.right
            if isinstance(r, A.Call) and r.name == "MAX" and len(r.args) == 1 and isinstance(r.args[0], A.ColumnRef):
                left, right = self._date_col(node.left, "filter"), self._date_col(r.args[0], "MAX")
                if left == right:
                    return left, TimeOp("todate", 0, "ALL")
        return None

    def _apply_time(self, ctx: Ctx, col: ColKey, op: TimeOp) -> Ctx:
        if ctx.time_col is not None and ctx.time_col != col:
            raise UnsupportedError("time intelligence over two different date columns")
        if ctx.time_ops and ctx.time_ops[-1].kind != "shift":
            raise UnsupportedError(
                "time intelligence applied inside a to-date or rolling-window calculation is not "
                "supported yet (the other nesting order is)"
            )
        return replace(ctx, time_col=col, time_ops=ctx.time_ops + (op,))

    def _time_join(self, leaf: Leaf, ctx_filters: list[Filter], ctx_group: list[int]) -> str:
        """Join the fact's actual date to the dates of the outer context.

        `dctx` holds the date-table part of the context (its filters and its
        group-by columns). A shift joins each actual date to the context date
        it was shifted from; the other operations join a date range derived
        from the first ("d0") and last ("d") context dates.
        """
        d, model = self.d, self.model
        ctx = leaf.ctx
        t_key, c_key = ctx.time_col  # type: ignore[misc]
        table = model.table(t_key)
        date_sql = d.to_date(self._row_sql(A.ColumnRef(table.name, model.column(t_key, c_key).name)))
        shifts = [op for op in ctx.time_ops if op.kind == "shift"]
        rng = ctx.time_ops[-1] if ctx.time_ops[-1].kind != "shift" else None

        refs = [self._group_ref(i) for i in ctx_group]
        tables: set[str] = set()
        for f in ctx_filters:
            tables |= self._expr_tables(f.expr)
        for ref in refs:
            tables |= self._expr_tables(ref)
        lines, conds = self._source(t_key, tables)
        conds = conds + [self._row_sql(f.expr) for f in ctx_filters]
        inner_from = " ".join(lines) + (" WHERE " + " AND ".join(conds) if conds else "")
        gcols = [f'{self._row_sql(ref)} AS "g{i}"' for ref, i in zip(refs, ctx_group)]

        if rng is None:
            date_alias = date_sql + ' AS "d"'
            inner = f"SELECT {', '.join([date_alias] + gcols)} {inner_from}"
            actual = date_sql
            for op in reversed(shifts):
                actual = d.date_add(actual, -op.n, op.unit)
            cond = f'"dctx"."d" = {actual}'
        else:
            bounds = [f'MIN({date_sql}) AS "d0"', f'MAX({date_sql}) AS "d"']
            inner = f"SELECT {', '.join(gcols + bounds)} {inner_from}"
            if refs:
                inner += " GROUP BY " + ", ".join(self._row_sql(ref) for ref in refs)
            first, last = '"dctx"."d0"', '"dctx"."d"'
            for op in shifts:
                first, last = d.date_add(first, op.n, op.unit), d.date_add(last, op.n, op.unit)
            if rng.kind == "todate":
                cond = f"{date_sql} <= {last}"
                if rng.unit != "ALL":
                    cond += f" AND {date_sql} >= {d.date_trunc(rng.unit, last)}"
            elif rng.kind == "window":  # rolling window of |n| units ending at the last date
                cond = f"{date_sql} <= {last} AND {date_sql} > {d.date_add(last, rng.n, rng.unit)}"
            elif rng.kind == "prev":  # the whole period before the one holding the first date
                start = d.date_trunc(rng.unit, first)
                cond = f"{date_sql} >= {d.date_add(start, -1, rng.unit)} AND {date_sql} < {start}"
            elif rng.kind == "next":  # the whole period after the one holding the last date
                start = d.date_add(d.date_trunc(rng.unit, last), 1, rng.unit)
                cond = f"{date_sql} >= {start} AND {date_sql} < {d.date_add(start, 1, rng.unit)}"
            elif rng.kind == "first":
                cond = f"{date_sql} = {first}"
            elif rng.kind == "last":
                cond = f"{date_sql} = {last}"
            elif rng.kind == "startof":
                cond = f"{date_sql} = {d.date_trunc(rng.unit, first)}"
            elif rng.kind == "endof":
                end = d.date_add(d.date_add(d.date_trunc(rng.unit, last), 1, rng.unit), -1, "DAY")
                cond = f"{date_sql} = {end}"
            else:  # parallel: whole periods, moved by n
                cond = (
                    f"{date_sql} >= {d.date_add(d.date_trunc(rng.unit, first), rng.n, rng.unit)} AND "
                    f"{date_sql} < {d.date_add(d.date_trunc(rng.unit, last), rng.n + 1, rng.unit)}"
                )
        return f'JOIN ({inner}) AS "dctx" ON {cond}'
