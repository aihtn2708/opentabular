"""Row-level expressions (inside iterators, calculated columns and row filters)
and the pure scalar operators and functions."""
from __future__ import annotations

from collections.abc import Callable

from opentabular.dax import ast as A
from opentabular.engine.common import (
    _AGG_FUNCS,
    _KNOWN_UNSUPPORTED,
    _PURE_FUNCS,
    _TIME_FUNCS,
    CompileError,
    UnsupportedError,
    _k,
    _Var,
)
from opentabular.model import Measure


class RowExpressionsMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    # -- row-level expressions -------------------------------------------
    def _rowify(self, node: A.Node, base: str | None, env: dict[str, _Var], rowvars: dict[str, A.Node]) -> A.Node:
        """Rewrite a row-context expression into canonical form: every column
        fully qualified, variables inlined, RELATED removed."""
        rec = lambda n: self._rowify(n, base, env, rowvars)  # noqa: E731
        if isinstance(node, (A.Num, A.Str, A.Bool)):
            return node
        if isinstance(node, A.BareRef):
            if base is not None:
                col = self.model.table(base).column(node.name)
                if col is not None:
                    c = self._column(col.table, col.name)
                    return A.ColumnRef(c.table, c.name)
            if self._find_measure(node.name) is not None:
                raise UnsupportedError(
                    f"measure [{node.name}] is referenced inside a row context "
                    "(context transition), which is not supported yet"
                )
            raise CompileError(f"unknown column [{node.name}]")
        if isinstance(node, A.ColumnRef):
            target = self._resolve_colref(node)
            if isinstance(target, Measure):
                raise UnsupportedError(
                    f"measure [{target.name}] is referenced inside a row context "
                    "(context transition), which is not supported yet"
                )
            if base is not None and _k(target.table) not in self.model.paths_from(base):
                raise CompileError(
                    f"'{target.table}'[{target.name}] cannot be reached from "
                    f"'{self.model.table(base).name}' through a many-to-one relationship"
                )
            return A.ColumnRef(target.table, target.name)
        if isinstance(node, A.NameRef):
            key = _k(node.name)
            if key in rowvars:
                return rowvars[key]
            var = env.get(key)
            if var is not None:
                if var.ast is None:
                    raise UnsupportedError(
                        f"variable '{node.name}' holds an aggregated value and is used inside a row "
                        "context, which is not supported yet"
                    )
                return var.ast
            raise CompileError(f"unknown name '{node.name}'")
        if isinstance(node, A.VarBlock):
            rv = dict(rowvars)
            for name, expr in node.vars:
                rv[_k(name)] = self._rowify(expr, base, env, rv)
            return self._rowify(node.body, base, env, rv)
        if isinstance(node, A.Unary):
            return A.Unary(node.op, rec(node.operand))
        if isinstance(node, A.Binary):
            return A.Binary(node.op, rec(node.left), rec(node.right))
        if isinstance(node, A.SetLiteral):
            return A.SetLiteral(tuple(rec(i) for i in node.items))
        if isinstance(node, A.Call):
            if node.name == "RELATED":
                self._arity(node, 1)
                return rec(node.args[0])
            if node.name in _AGG_FUNCS:
                raise UnsupportedError(
                    f"{node.name} inside a row context needs context transition, which is not supported yet"
                )
            return A.Call(node.name, tuple(rec(a) for a in node.args))
        raise CompileError("expression is not valid in a row context")

    def _row_sql(self, node: A.Node, colsql: Callable[[str, str], str] | None = None) -> str:
        colsql = colsql or self._colsql
        if isinstance(node, A.InSet):
            if node.keys:
                raise UnsupportedError("a filter computed from measures cannot be used here yet")
            conds = [self.d.null_safe_eq(f'"fx"."{col}"', self._row_sql(ref, colsql)) for ref, col in node.targets]
            return f'EXISTS (SELECT 1 FROM "{node.source}" AS "fx" WHERE {" AND ".join(conds) or "TRUE"})'
        if isinstance(node, A.ColumnRef):
            col = self.model.column(node.table, node.column)
            if col.expression is not None:
                inner = self._row_sql(self._calc_ast(col), colsql)
                key = self.model.key_column(col.table)
                if key is not None and key.expression is None:
                    # No calculated value on the blank row that stands in for
                    # fact rows without a matching row in this table.
                    return f"(CASE WHEN {colsql(key.table, key.name)} IS NULL THEN NULL ELSE {inner} END)"
                return f"({inner})"
            return colsql(node.table, node.column)
        return self._pure(node, lambda n: self._row_sql(n, colsql))

    # -- pure scalar operators and functions -----------------------------
    def _pure(self, node: A.Node, rec: Callable[[A.Node], str]) -> str:
        d = self.d
        if isinstance(node, A.Num):
            return node.text
        if isinstance(node, A.Str):
            return d.string(node.value)
        if isinstance(node, A.Bool):
            return "TRUE" if node.value else "FALSE"
        if isinstance(node, A.Unary):
            x = rec(node.operand)
            if node.op == "-":
                return f"(-{x})"
            if node.op == "+":
                return x
            return f"(NOT {x})"
        if isinstance(node, A.Binary):
            op = node.op
            if op == "IN":
                if not isinstance(node.right, A.SetLiteral) or not node.right.items:
                    raise UnsupportedError("IN is supported with a non-empty list such as {1, 2, 3}")
                items = ", ".join(rec(i) for i in node.right.items)
                return f"({rec(node.left)} IN ({items}))"
            a, b = rec(node.left), rec(node.right)
            if op in ("+", "-"):
                # DAX: BLANK counts as 0 in addition, but BLANK + BLANK is BLANK.
                a_lit, b_lit = isinstance(node.left, A.Num), isinstance(node.right, A.Num)
                if a_lit and b_lit:
                    return f"({a} {op} {b})"
                if a_lit:
                    return f"({a} {op} COALESCE({b}, 0))"
                if b_lit:
                    return f"(COALESCE({a}, 0) {op} {b})"
                return (
                    f"(CASE WHEN {a} IS NULL AND {b} IS NULL THEN NULL "
                    f"ELSE COALESCE({a}, 0) {op} COALESCE({b}, 0) END)"
                )
            if op == "*":
                return f"({a} * {b})"
            if op == "/":
                return f"(CAST({a} AS DOUBLE) / NULLIF({b}, 0))"
            if op == "^":
                return f"POWER({a}, {b})"
            if op == "&":
                return f"(COALESCE(CAST({a} AS VARCHAR), '') || COALESCE(CAST({b} AS VARCHAR), ''))"
            if op in ("=", "<>", "<", "<=", ">", ">="):
                return f"({a} {op} {b})"
            if op == "&&":
                return f"({a} AND {b})"
            if op == "||":
                return f"({a} OR {b})"
            raise CompileError(f"unknown operator {op}")
        if isinstance(node, A.Call):
            return self._pure_call(node, rec)
        if isinstance(node, A.SetLiteral):
            raise UnsupportedError("a table constructor {...} is only supported on the right of IN")
        raise CompileError(f"cannot compile {type(node).__name__} here")

    def _pure_call(self, node: A.Call, rec: Callable[[A.Node], str]) -> str:
        name, args = node.name, node.args
        if name not in _PURE_FUNCS:
            if name in _KNOWN_UNSUPPORTED or name in _TIME_FUNCS or name in (
                "ALL", "REMOVEFILTERS", "ALLEXCEPT", "KEEPFILTERS", "FILTER"
            ):
                raise UnsupportedError(f"{name} is not supported in this position yet")
            raise UnsupportedError(f"DAX function {name} is not supported yet")
        a = [rec(x) for x in args] if name != "SWITCH" else []
        n = len(args)

        def need(*allowed: int) -> None:
            self._arity(node, *allowed)

        if name == "IF":
            need(2, 3)
            other = a[2] if n == 3 else "NULL"
            return f"(CASE WHEN {a[0]} THEN {a[1]} ELSE {other} END)"
        if name == "SWITCH":
            if n < 3:
                raise CompileError("SWITCH needs an expression and at least one value/result pair")
            subject = args[0]
            rest = [rec(x) for x in args[1:]]
            pairs, default = rest, "NULL"
            if len(rest) % 2 == 1:
                pairs, default = rest[:-1], rest[-1]
            if (isinstance(subject, A.Bool) and subject.value) or (
                isinstance(subject, A.Call) and subject.name == "TRUE"
            ):
                whens = " ".join(f"WHEN {pairs[i]} THEN {pairs[i + 1]}" for i in range(0, len(pairs), 2))
            else:
                s = rec(subject)
                whens = " ".join(f"WHEN {s} = {pairs[i]} THEN {pairs[i + 1]}" for i in range(0, len(pairs), 2))
            return f"(CASE {whens} ELSE {default} END)"
        if name == "DIVIDE":
            need(2, 3)
            alt = a[2] if n == 3 else "NULL"
            return (
                f"(CASE WHEN {a[1]} IS NULL OR {a[1]} = 0 THEN {alt} "
                f"ELSE CAST({a[0]} AS DOUBLE) / {a[1]} END)"
            )
        if name == "COALESCE":
            if n < 2:
                raise CompileError("COALESCE needs at least 2 arguments")
            return f"COALESCE({', '.join(a)})"
        if name == "ISBLANK":
            need(1)
            return f"({a[0]} IS NULL)"
        if name == "BLANK":
            need(0)
            return "NULL"
        if name in ("TRUE", "FALSE"):
            need(0)
            return name
        if name == "AND":
            need(2)
            return f"({a[0]} AND {a[1]})"
        if name == "OR":
            need(2)
            return f"({a[0]} OR {a[1]})"
        if name == "NOT":
            need(1)
            return f"(NOT {a[0]})"
        if name in ("MIN", "MAX"):
            need(2)
            return f"{'LEAST' if name == 'MIN' else 'GREATEST'}({a[0]}, {a[1]})"
        if name == "ROUND":
            need(2)
            return f"ROUND({a[0]}, {a[1]})"
        if name == "POWER":
            need(2)
            return f"POWER({a[0]}, {a[1]})"
        if name == "MOD":
            need(2)
            return f"MOD({a[0]}, {a[1]})"
        one_arg = {"ABS": "ABS", "INT": "FLOOR", "SQRT": "SQRT", "EXP": "EXP", "LN": "LN",
                   "UPPER": "UPPER", "LOWER": "LOWER", "LEN": "LENGTH", "TRIM": "TRIM"}
        if name in one_arg:
            need(1)
            return f"{one_arg[name]}({a[0]})"
        if name in ("YEAR", "QUARTER", "MONTH", "DAY"):
            need(1)
            return f"EXTRACT({name} FROM {a[0]})"
        if name == "DATE":
            need(3)
            if all(isinstance(x, A.Num) and x.text.isdigit() for x in args):
                y, m, dd = (int(x.text) for x in args)
                if 1 <= m <= 12 and 1 <= dd <= 31:  # a literal date is portable across databases
                    return f"CAST('{y:04d}-{m:02d}-{dd:02d}' AS DATE)"
            return self.d.make_date(*a)
        if name in ("LEFT", "RIGHT"):
            need(1, 2)
            return f"{name}({a[0]}, {a[1] if n == 2 else 1})"
        if name == "CONCATENATE":
            need(2)
            return f"(COALESCE(CAST({a[0]} AS VARCHAR), '') || COALESCE(CAST({a[1]} AS VARCHAR), ''))"
        if name in ("USERNAME", "USERPRINCIPALNAME"):
            need(0)
            if self.user is None:
                raise CompileError(f"{name}() needs a signed-in user; pass one with --user")
            return self.d.string(self.user)
        if name == "CONTAINSSTRING":
            need(2)
            return f"(POSITION(LOWER({a[1]}) IN LOWER({a[0]})) > 0)"
        raise UnsupportedError(f"DAX function {name} is not supported yet")
