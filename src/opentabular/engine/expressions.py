"""Measure-level expressions: walking a measure while tracking the filter context."""
from __future__ import annotations

from dataclasses import replace

from opentabular.dax import ast as A
from opentabular.engine.common import (
    _AGG_FUNCS,
    _BOUNDARY_FUNCS,
    _CLOSING,
    _ITER_AGG,
    _SIMPLE_AGG,
    _TIME_FUNCS,
    CompileError,
    Ctx,
    _k,
    _Var,
)
from opentabular.model import Column, Measure


class MeasureExpressionsMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    # -- measure-level expressions ---------------------------------------
    def _scalar(self, node: A.Node, ctx: Ctx, env: dict[str, _Var], stack: tuple[str, ...]) -> str:
        rec = lambda n: self._scalar(n, ctx, env, stack)  # noqa: E731

        if isinstance(node, A.BareRef):
            m = self._find_measure(node.name)
            if m is None:
                raise CompileError(
                    f"[{node.name}] is not a measure, and a column cannot be used here without an aggregation"
                )
            return self._measure_ref(m, ctx, stack)
        if isinstance(node, A.ColumnRef):
            target = self._resolve_colref(node)
            if isinstance(target, Measure):
                return self._measure_ref(target, ctx, stack)
            if ctx.rowctx:
                key = (_k(target.table), _k(target.name))
                for j in self.row_cols:
                    c = self.group_cols[j]
                    if (_k(c.table), _k(c.name)) == key:
                        return f'"s"."g{j}"'
            raise CompileError(
                f"'{target.table}'[{target.name}] is used without an aggregation such as SUM"
            )
        if isinstance(node, A.NameRef):
            var = env.get(_k(node.name))
            if var is None:
                raise CompileError(f"unknown name '{node.name}'")
            return f"({var.sql})"
        if isinstance(node, A.TableRef):
            raise CompileError(f"table '{node.name}' cannot be used as a value")
        if isinstance(node, A.VarBlock):
            env2 = dict(env)
            for name, expr in node.vars:
                sql = self._scalar(expr, ctx, env2, stack)
                const = self._inline_consts(expr, env2) if self._const_with(expr, env2) else None
                env2[_k(name)] = _Var(sql, const, expr, ctx, dict(env2))
            return self._scalar(node.body, ctx, env2, stack)
        if isinstance(node, A.Call):
            name = node.name
            if name in _SIMPLE_AGG and not (name in ("MIN", "MAX") and len(node.args) == 2):
                return self._simple_agg(name, node, ctx)
            if name in _ITER_AGG:
                self._arity(node, 2)
                plan = self._iter_plan(node.args[0], ctx, node.args[1], env)
                if plan is not None:
                    return self._nested(_ITER_AGG[name], plan, env, stack)
                base, row_filters, ctx2 = self._table_arg(node.args[0], ctx, env)
                expr = self._rowify(node.args[1], base, env, {})
                return self._leaf(_ITER_AGG[name], base, expr, row_filters, ctx2)
            if name == "COUNTROWS":
                self._arity(node, 1)
                arg = node.args[0]
                if isinstance(arg, A.Call) and arg.name in ("VALUES", "DISTINCT") and len(arg.args) == 1 \
                        and isinstance(arg.args[0], A.ColumnRef):
                    return self._simple_agg("DISTINCTCOUNT", A.Call("DISTINCTCOUNT", arg.args), ctx)
                plan = self._iter_plan(arg, ctx, A.Num("1"), env)
                if plan is not None:
                    return self._nested("SUM", plan, env, stack)
                base, row_filters, ctx2 = self._table_arg(arg, ctx, env)
                return self._leaf("COUNTROWS", base, None, row_filters, ctx2)
            if name == "CALCULATE":
                if not node.args:
                    raise CompileError("CALCULATE needs an expression")
                new_ctx = self._apply_filters(self._transition(ctx), node.args[1:], env, stack)
                return self._scalar(node.args[0], new_ctx, env, stack)
            if name in ("TOTALYTD", "TOTALQTD", "TOTALMTD"):
                if len(node.args) not in (2, 3):
                    raise CompileError(f"{name} takes 2 or 3 arguments")
                dates = A.Call("DATES" + name[5:], (node.args[1],))
                new_ctx = self._apply_filters(self._transition(ctx), (dates,) + tuple(node.args[2:]), env, stack)
                return self._scalar(node.args[0], new_ctx, env, stack)
            if name == "RELATED":
                if ctx.rowctx and len(node.args) == 1:
                    return rec(node.args[0])
                raise CompileError("RELATED needs a row context (use it inside SUMX, FILTER, ...)")
            if name in ("SELECTEDMEASURE", "SELECTEDMEASURENAME", "ISSELECTEDMEASURE", "SELECTEDMEASUREFORMATSTRING"):
                if not self._measuring:
                    raise CompileError(f"{name} can only be used in a calculation item")
                m = self._measuring[-1]
                if name == "SELECTEDMEASURE":
                    self._arity(node, 0)
                    self._measuring.pop()
                    try:
                        return self._scalar(self._measure_ast(m), self._transition(ctx), {}, stack)
                    finally:
                        self._measuring.append(m)
                if name == "SELECTEDMEASURENAME":
                    return self.d.string(m.name)
                if name == "SELECTEDMEASUREFORMATSTRING":
                    return self.d.string(m.format_string) if m.format_string else "NULL"
                names = []
                for a in node.args:
                    target = (self._find_measure(a.name) if isinstance(a, A.BareRef) else
                              self._resolve_colref(a) if isinstance(a, A.ColumnRef) else None)
                    if not isinstance(target, Measure):
                        raise CompileError("ISSELECTEDMEASURE expects measure references")
                    names.append(_k(target.name))
                return "TRUE" if _k(m.name) in names else "FALSE"
            if name in ("SELECTEDVALUE", "HASONEVALUE", "ISINSCOPE", "ISFILTERED") and node.args \
                    and isinstance(node.args[0], A.ColumnRef):
                col = self._resolve_colref(node.args[0])
                if isinstance(col, Column) and self.model.table(col.table).is_calc_group:
                    table = self.model.table(col.table)
                    shown = ctx.calc[1] if ctx.calc is not None and ctx.calc[0] == _k(table.name) else None
                    active = shown is not None
                    if name == "SELECTEDVALUE":
                        item = next((i for i in table.calc_items or [] if i.name == shown), None)
                        value = table.calc_value(col, item) if item is not None else None
                        if value is None:
                            return rec(node.args[1]) if len(node.args) == 2 else "NULL"
                        return self.d.string(value) if isinstance(value, str) else str(value)
                    if name == "ISINSCOPE":
                        return "TRUE" if (_k(col.table), _k(col.name)) in self._calc_grouped else "FALSE"
                    return "TRUE" if active else "FALSE"
            if name in ("SELECTEDVALUE", "HASONEVALUE"):
                self._arity(node, *((1, 2) if name == "SELECTEDVALUE" else (1,)))
                col = self._resolve_colref(node.args[0]) if isinstance(node.args[0], A.ColumnRef) else None
                if not isinstance(col, Column):
                    raise CompileError(f"{name} expects a column reference such as Table[Column]")
                ref = A.ColumnRef(col.table, col.name)
                if name == "HASONEVALUE":
                    return f"COALESCE({self._leaf('HASONE', _k(col.table), ref, (), ctx)}, FALSE)"
                value = self._leaf("ONEVALUE", _k(col.table), ref, (), ctx)
                return f"COALESCE({value}, {rec(node.args[1])})" if len(node.args) == 2 else value
            if name in ("ISINSCOPE", "ISFILTERED"):
                self._arity(node, 1)
                col = self._resolve_colref(node.args[0]) if isinstance(node.args[0], A.ColumnRef) else None
                if not isinstance(col, Column):
                    raise CompileError(f"{name} expects a column reference such as Table[Column]")
                key = (_k(col.table), _k(col.name))
                grouped = any(
                    (_k(self.group_cols[i].table), _k(self.group_cols[i].name)) == key for i in ctx.group
                )
                filtered = grouped or (name == "ISFILTERED" and any(key in f.columns for f in ctx.filters))
                return "TRUE" if filtered else "FALSE"
            if name == "RANKX":
                return self._rankx(node, ctx, env, stack)
            if name == "CONCATENATEX":
                return self._concatenatex(node, ctx, env, stack)
            if name in _CLOSING:
                if len(node.args) not in (2, 3):
                    raise CompileError(f"{name} takes 2 or 3 arguments")
                end = A.Call(_CLOSING[name], (node.args[1],))
                return rec(A.Call("CALCULATE", (node.args[0], end) + tuple(node.args[2:])))
            if name in _BOUNDARY_FUNCS:
                self._arity(node, 1)
                col = self.model.column(*self._date_col(node.args[0], name))
                kind, unit = _BOUNDARY_FUNCS[name]
                ref = A.ColumnRef(col.table, col.name)
                if kind in ("first", "startof"):
                    value = self._simple_agg("MIN", A.Call("MIN", (ref,)), ctx)
                    return value if kind == "first" else self.d.date_trunc(unit, value)
                value = self._simple_agg("MAX", A.Call("MAX", (ref,)), ctx)
                if kind == "last":
                    return value
                start = self.d.date_add(self.d.date_trunc(unit, value), 1, unit)
                return self.d.date_add(start, -1, "DAY")
        return self._pure(node, rec)

    def _measure_ref(self, m: Measure, ctx: Ctx, stack: tuple[str, ...]) -> str:
        key = _k(m.name)
        if key in stack:
            raise CompileError(f"circular reference: measure [{m.name}] refers to itself")
        if ctx.calc is not None:
            # A calculation item replaces the measure reference. It is applied
            # once: measures evaluated inside it see no calculation item.
            item_ast = self._item_ast(*ctx.calc)
            self._measuring.append(m)
            try:
                return self._scalar(item_ast, self._transition(replace(ctx, calc=None)), {}, stack + (key,))
            except CompileError as e:
                raise type(e)(f"in calculation item '{ctx.calc[1]}' applied to [{m.name}]: {e}") from None
            finally:
                self._measuring.pop()
        try:
            return self._scalar(self._measure_ast(m), self._transition(ctx), {}, stack + (key,))
        except CompileError as e:
            if str(e).startswith("in measure ["):
                raise
            raise type(e)(f"in measure [{m.name}]: {e}") from None

    def _const_with(self, node: A.Node, env: dict[str, _Var]) -> bool:
        for n in A.walk(node):
            if isinstance(n, A.NameRef):
                var = env.get(_k(n.name))
                if var is None or var.ast is None:
                    return False
            elif isinstance(n, (A.ColumnRef, A.BareRef, A.TableRef, A.VarBlock)) or (
                    isinstance(n, A.Call) and n.name in _AGG_FUNCS | _TIME_FUNCS | {"RELATED"}):
                return False
        return True

    def _inline_consts(self, node: A.Node, env: dict[str, _Var]) -> A.Node:
        if isinstance(node, A.NameRef):
            return env[_k(node.name)].ast  # type: ignore[return-value]
        if isinstance(node, A.Call):
            return A.Call(node.name, tuple(self._inline_consts(a, env) for a in node.args))
        if isinstance(node, A.Unary):
            return A.Unary(node.op, self._inline_consts(node.operand, env))
        if isinstance(node, A.Binary):
            return A.Binary(node.op, self._inline_consts(node.left, env), self._inline_consts(node.right, env))
        if isinstance(node, A.SetLiteral):
            return A.SetLiteral(tuple(self._inline_consts(a, env) for a in node.items))
        return node

    @staticmethod
    def _arity(node: A.Call, *allowed: int) -> None:
        if len(node.args) not in allowed:
            want = " or ".join(str(a) for a in allowed)
            raise CompileError(f"{node.name} takes {want} argument(s), got {len(node.args)}")

    def _simple_agg(self, name: str, node: A.Call, ctx: Ctx) -> str:
        self._arity(node, 1)
        arg = node.args[0]
        if not isinstance(arg, A.ColumnRef):
            raise CompileError(f"{name} expects a column reference such as Table[Column]")
        col = self._resolve_colref(arg)
        if isinstance(col, Measure):
            raise CompileError(f"{name} expects a column, but [{col.name}] is a measure")
        return self._leaf(_SIMPLE_AGG[name], _k(col.table), A.ColumnRef(col.table, col.name), (), ctx)
