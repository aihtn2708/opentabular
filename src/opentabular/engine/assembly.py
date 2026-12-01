"""Final assembly: the spine of group-by combinations, leaves joined to it, the
measure arithmetic on top, and ordering."""
from __future__ import annotations

import re

from opentabular.engine.common import (
    CompiledQuery,
    CompileError,
    OutputColumn,
    Query,
    TableLeaf,
    _indent,
    _k,
)
from opentabular.model import Measure


class AssemblyMixin:
    """Part of QueryCompiler; see opentabular.engine.compiler."""

    # -- final assembly --------------------------------------------------
    def _core(self) -> tuple[list[str], list[str]]:
        """The CTEs (one per leaf, plus the spine "s") and the FROM clause
        that joins every leaf to the spine."""
        d = self.d
        n_group = len(self.group_cols)
        ctes: list[str] = []
        leaves: list[tuple[object, str]] = []  # the leaves joined to the spine
        leaf_keys: list[tuple[int, ...]] = []
        for leaf, idx in list(self.leaves.items()):  # in creation order: a block may use earlier ones
            sql, keys = self._leaf_sql(leaf)
            ctes.append(f'"{idx}" AS (\n{_indent(sql)}\n)')
            if not isinstance(leaf, TableLeaf):
                leaves.append((leaf, idx))
                leaf_keys.append(keys)

        if n_group == 0:
            from_ = ['FROM (SELECT 1 AS "one") AS "s"']
            from_ += [f'CROSS JOIN "{idx}"' for _, idx in leaves]
            return ctes, from_

        all_keys = tuple(range(n_group))
        if leaves and all(k == all_keys for k in leaf_keys):
            spine = "\nUNION\n".join(
                "SELECT " + ", ".join(f'"g{i}"' for i in all_keys) + f' FROM "{idx}"'
                for _, idx in leaves
            )
        else:
            # Some measure is not at the full grain (or there is none), so
            # take every combination of the dimension values, plus the keys
            # of the full-grain leaves so that blank members (fact rows
            # with no matching dimension row) are not lost.
            parts = [self._dimension_spine()] + [
                "SELECT " + ", ".join(f'"g{i}"' for i in all_keys) + f' FROM "{idx}"'
                for (_, idx), k in zip(leaves, leaf_keys) if k == all_keys
            ]
            spine = "\nUNION\n".join(parts)
        ctes.append(f'"s" AS (\n{_indent(spine)}\n)')
        from_ = ['FROM "s"']
        for (_, idx), keys in zip(leaves, leaf_keys):
            if keys:
                on = " AND ".join(d.null_safe_eq(f'"s"."g{i}"', f'"{idx}"."g{i}"') for i in keys)
                from_.append(f'LEFT JOIN "{idx}" ON {on}')
            else:
                from_.append(f'CROSS JOIN "{idx}"')
        return ctes, from_

    def _assemble(self, query: Query, measures: list[tuple[str, str, Measure | None]]) -> CompiledQuery:
        d = self.d
        n_group = len(self.group_cols)
        ctes, from_ = self._core()

        # Output names: plain column name unless two outputs would collide.
        names = [c.name for c in self.group_cols] + [m[0] for m in measures]
        folded = [n.casefold() for n in names]
        out_cols: list[OutputColumn] = []
        for c in self.group_cols:
            name = c.name if folded.count(c.name.casefold()) == 1 else f"{c.table}[{c.name}]"
            out_cols.append(OutputColumn(name, "dimension", c.format_string, f"{c.table}[{c.name}]"))
        for name, _, m in measures:
            if m is None:
                out_cols.append(OutputColumn(name, "measure", None, name, trust="ad hoc"))
            else:
                out_cols.append(OutputColumn(name, "measure", m.format_string, name, m.trust, m.owner))

        select: list[str] = [f'"s"."g{i}" AS {d.quote(out_cols[i].name)}' for i in range(n_group)]
        select += [f"{sql} AS {d.quote(name)}" for name, sql, _ in measures]

        body = "SELECT " + ",\n       ".join(select) + "\n" + "\n".join(from_)
        outer = [f'SELECT * FROM (\n{_indent(body)}\n) AS "r"']
        if measures:
            outer.append("WHERE " + " OR ".join(f"{d.quote(m[0])} IS NOT NULL" for m in measures))
        order = self._order_by(query, out_cols)
        if order:
            outer.append("ORDER BY " + ", ".join(order))
        if query.limit is not None:
            if not isinstance(query.limit, int) or query.limit < 0:
                raise CompileError("limit must be a non-negative integer")
            outer.append(f"LIMIT {query.limit}")
        sql = ("WITH " + ",\n".join(ctes) + "\n" if ctes else "") + "\n".join(outer)
        return CompiledQuery(sql, out_cols)

    def _dimension_spine(self) -> str:
        """All combinations of the group-by values, one sub-select per table."""
        d = self.d
        by_table: dict[str, list[int]] = {}
        for i, c in enumerate(self.group_cols):
            by_table.setdefault(_k(c.table), []).append(i)
        parts = []
        for n, (tk, idxs) in enumerate(by_table.items()):
            table = self.model.table(tk)
            if table.is_calc_group:
                def lit(v):
                    return "NULL" if v is None else d.string(v) if isinstance(v, str) else str(v)
                rows = [", ".join(f'{lit(table.calc_value(self.group_cols[i], it))} AS "g{i}"' for i in idxs)
                        for it in self._calc_items]
                body = " UNION ALL ".join(f"SELECT {r}" for r in rows) or (
                    "SELECT " + ", ".join(f'NULL AS "g{i}"' for i in idxs) + " WHERE FALSE")
                parts.append(f'({body}) AS "d{n}"')
                continue
            refs = [self._group_ref(i) for i in idxs]
            filters = [f for f in self.query_filters if f.tables == {tk}]
            tables: set[str] = set()
            for node in refs + [f.expr for f in filters]:
                tables |= self._expr_tables(node)
            lines, conds = self._source(tk, tables)
            conds = conds + [self._row_sql(f.expr) for f in filters]
            cols = ", ".join(f'{self._row_sql(ref)} AS "g{i}"' for ref, i in zip(refs, idxs))
            sql = f"SELECT DISTINCT {cols} " + " ".join(lines)
            if conds:
                sql += " WHERE " + " AND ".join(conds)
            parts.append(f'({sql}) AS "d{n}"')
        return "SELECT * FROM " + "\nCROSS JOIN ".join(parts)

    def _order_by(self, query: Query, out_cols: list[OutputColumn]) -> list[str]:
        d = self.d
        by_name = {c.name.casefold(): c.name for c in out_cols}
        def ref_key(text: str) -> str:  # 'Product'[Color] and Product[Color] alike
            m = re.match(r"^\s*'?((?:[^'\[]|'')+?)'?\s*\[(.+)\]\s*$", text)
            return f"\x00{m.group(1).replace(chr(39) * 2, chr(39))}[{m.group(2)}]".casefold() if m else text.casefold()

        for c in out_cols:
            if c.source:
                by_name.setdefault(c.source.casefold(), c.name)
                by_name.setdefault(ref_key(c.source), c.name)
        order: list[str] = []
        for spec in query.order_by:
            text = str(spec).strip()
            direction = "ASC"
            low = text.lower()
            if low.endswith(" desc"):
                text, direction = text[:-5].strip(), "DESC"
            elif low.endswith(" asc"):
                text = text[:-4].strip()
            key = text.strip("[]").casefold() if text.startswith("[") else text.casefold()
            if key not in by_name and "[" in text:
                key = ref_key(text)
            if key not in by_name:
                raise CompileError(f"order_by {spec!r} is not an output column")
            order.append(f"{d.quote(by_name[key])} {direction} NULLS LAST")
        if not order:
            order = [f"{d.quote(c.name)} ASC NULLS LAST" for c in out_cols if c.kind == "dimension"]
        return order
