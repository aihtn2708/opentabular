"""How SQL is written for the engine's own database (DuckDB); other databases
are reached by transpiling (see transpile.py)."""
from __future__ import annotations


class DuckDBDialect:
    name = "duckdb"

    def quote(self, ident: str) -> str:
        return '"' + ident.replace('"', '""') + '"'

    def string(self, value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def null_safe_eq(self, a: str, b: str) -> str:
        return f"{a} IS NOT DISTINCT FROM {b}"

    def to_date(self, expr: str) -> str:
        return f"CAST({expr} AS DATE)"

    def date_add(self, expr: str, n: int, unit: str) -> str:
        if unit == "QUARTER":
            n, unit = n * 3, "MONTH"
        if n == 0:
            return expr
        sign = "+" if n > 0 else "-"
        return f"CAST({expr} {sign} INTERVAL {abs(n)} {unit} AS DATE)"

    def date_trunc(self, unit: str, expr: str) -> str:
        return f"CAST(date_trunc('{unit.lower()}', {expr}) AS DATE)"

    def make_date(self, y: str, m: str, d: str) -> str:
        return f"make_date(CAST({y} AS INTEGER), CAST({m} AS INTEGER), CAST({d} AS INTEGER))"
