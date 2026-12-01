"""Errors, the semantic query, and the data structures and function tables the
compiler's parts share."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from opentabular.dax import ast as A


class CompileError(Exception):
    """The query or a measure is invalid."""


class UnsupportedError(CompileError):
    """Valid DAX that this compiler does not translate yet."""



@dataclass
class Query:
    """A semantic query.

    measures  names of model measures (or "Name = <DAX>" when ad-hoc measures
              are allowed)
    group_by  columns as "Table[Column]"
    filters   DAX predicates over one column, e.g. "Product[Color] = \"Red\"",
              or dicts {"column": "Product[Color]", "op": "=", "value": "Red"}
    order_by  output column names, optionally followed by " desc"
    """

    measures: list[Any] = field(default_factory=list)  # names, or (name, parsed DAX)
    group_by: list[str] = field(default_factory=list)
    filters: list[Any] = field(default_factory=list)  # DAX text, dicts, or parsed DAX
    order_by: list[str] = field(default_factory=list)
    limit: int | None = None
    # Measures defined by the query itself (DEFINE MEASURE): (table, name, parsed DAX).
    defines: list[tuple[str, str, object]] = field(default_factory=list)


@dataclass
class OutputColumn:
    name: str
    kind: str  # "dimension" | "measure"
    format_string: str | None = None
    source: str | None = None  # Table[Column] or measure name
    # Measures only. certified / governed: defined in the model.
    # ad hoc: written in the query, so not reviewed with the model.
    trust: str | None = None
    owner: str | None = None


@dataclass
class CompiledQuery:
    sql: str
    columns: list[OutputColumn]


ColKey = tuple[str, str]  # (table name, column name), casefolded


@dataclass(frozen=True)
class Filter:
    columns: frozenset[ColKey]
    expr: A.Node  # row-level predicate with canonical column references

    @property
    def tables(self) -> frozenset[str]:
        return frozenset(t for t, _ in self.columns)


@dataclass(frozen=True)
class TimeOp:
    kind: str  # "shift" | "todate" | "window"
    n: int = 0
    unit: str = "YEAR"  # YEAR | QUARTER | MONTH | DAY | ALL


@dataclass(frozen=True)
class Ctx:
    """A filter context: which group-by columns still apply, plus filters."""

    group: tuple[int, ...] = ()
    filters: tuple[Filter, ...] = ()
    time_col: ColKey | None = None
    time_ops: tuple[TimeOp, ...] = ()
    # True while iterating the values of a column (see `_nested`): the
    # iterated columns are readable but do not filter until a measure
    # reference or CALCULATE performs the context transition.
    rowctx: bool = False
    # Names of inactive relationships switched on by USERELATIONSHIP.
    userel: frozenset[str] = frozenset()
    # The calculation item in effect: (calculation group table key, item name).
    calc: tuple[str, str] | None = None


@dataclass(frozen=True)
class NestedLeaf:
    """An aggregate over the rows of an inner query: `SUMX(VALUES(col), [M])`."""

    agg: str
    sql: str  # inner query: columns g0..gN (outer keys first), then v (and o)
    keys: tuple[int, ...]  # outer group-by indexes of the first len(keys) columns
    top: int | None = None  # TOPN: keep the best `top` rows per outer key, by column o
    top_asc: bool = False
    weighted: bool = False  # each inner row stands for w identical rows (column w)
    params: tuple = ()  # CONCATENATEX: (separator SQL, order by o?, descending?)


@dataclass(frozen=True)
class TableLeaf:
    """An inner query kept as a table (not aggregated, not joined): RANKX
    compares the current value against its rows."""

    sql: str
    keys: tuple[int, ...]


@dataclass(frozen=True)
class Leaf:
    agg: str  # SUM AVG MIN MAX COUNT DCOUNT DCOUNT_NB COUNTROWS
    base: str  # casefolded table name
    expr: A.Node | None
    row_filters: tuple[A.Node, ...]
    ctx: Ctx
    params: tuple = ()  # extra settings of the aggregate (CONCATENATEX: separator)
    # Group-by indexes whose value comes from a set filter rather than from
    # the row (the set was computed per value of that column, see InSet).
    via: tuple[int, ...] = ()


@dataclass
class _Var:
    sql: str
    ast: A.Node | None  # set when the variable is a constant expression
    # Where an aggregated variable was defined, so that an inner query can
    # evaluate it again for each of its cells.
    node: A.Node | None = None
    ctx: Ctx | None = None
    env: dict[str, _Var] | None = None


_SIMPLE_AGG = {
    "SUM": "SUM", "AVERAGE": "AVG", "MIN": "MIN", "MAX": "MAX",
    "COUNT": "COUNT", "COUNTA": "COUNT",
    "DISTINCTCOUNT": "DCOUNT", "DISTINCTCOUNTNOBLANK": "DCOUNT_NB",
}
_ITER_AGG = {"SUMX": "SUM", "AVERAGEX": "AVG", "MINX": "MIN", "MAXX": "MAX", "COUNTX": "COUNT"}
_AGG_FUNCS = set(_SIMPLE_AGG) | set(_ITER_AGG) | {
    "COUNTROWS", "CALCULATE", "TOTALYTD", "TOTALQTD", "TOTALMTD", "RANKX", "SELECTEDVALUE", "HASONEVALUE",
    "CONCATENATEX", "CLOSINGBALANCEMONTH", "CLOSINGBALANCEQUARTER", "CLOSINGBALANCEYEAR",
    "SELECTEDMEASURE",
}
# Date boundaries: a filter to one date, or that date as a value.
_BOUNDARY_FUNCS = {
    "FIRSTDATE": ("first", "DAY"), "LASTDATE": ("last", "DAY"),
    "STARTOFMONTH": ("startof", "MONTH"), "STARTOFQUARTER": ("startof", "QUARTER"),
    "STARTOFYEAR": ("startof", "YEAR"), "ENDOFMONTH": ("endof", "MONTH"),
    "ENDOFQUARTER": ("endof", "QUARTER"), "ENDOFYEAR": ("endof", "YEAR"),
}
_CLOSING = {"CLOSINGBALANCEMONTH": "ENDOFMONTH", "CLOSINGBALANCEQUARTER": "ENDOFQUARTER",
            "CLOSINGBALANCEYEAR": "ENDOFYEAR"}
_PERIOD_FUNCS = {
    "PREVIOUSDAY": ("prev", "DAY"), "PREVIOUSMONTH": ("prev", "MONTH"),
    "PREVIOUSQUARTER": ("prev", "QUARTER"), "PREVIOUSYEAR": ("prev", "YEAR"),
    "NEXTDAY": ("next", "DAY"), "NEXTMONTH": ("next", "MONTH"),
    "NEXTQUARTER": ("next", "QUARTER"), "NEXTYEAR": ("next", "YEAR"),
}
_TIME_FUNCS = {
    "SAMEPERIODLASTYEAR", "DATEADD", "DATESYTD", "DATESQTD", "DATESMTD", "DATESINPERIOD",
    "PARALLELPERIOD",
} | set(_PERIOD_FUNCS) | set(_BOUNDARY_FUNCS)
_UNITS = {"YEAR", "QUARTER", "MONTH", "DAY"}
_KNOWN_UNSUPPORTED = {
    "CROSSFILTER", "VALUES", "DISTINCT", "SUMMARIZE", "SUMMARIZECOLUMNS", "ADDCOLUMNS",
    "EARLIER", "LOOKUPVALUE", "CALCULATETABLE", "GENERATE", "CROSSJOIN",
    "OFFSET", "INDEX", "WINDOW", "OPENINGBALANCEMONTH", "OPENINGBALANCEQUARTER", "OPENINGBALANCEYEAR",
    "LASTNONBLANK", "FIRSTNONBLANK", "LASTNONBLANKVALUE", "FIRSTNONBLANKVALUE",
}

_PURE_FUNCS = {
    "IF", "SWITCH", "DIVIDE", "COALESCE", "ISBLANK", "BLANK", "TRUE", "FALSE", "AND", "OR",
    "NOT", "MIN", "MAX", "ABS", "ROUND", "INT", "SQRT", "POWER", "MOD", "EXP", "LN", "YEAR",
    "QUARTER", "MONTH", "DAY", "DATE", "UPPER", "LOWER", "LEN", "LEFT", "RIGHT", "TRIM",
    "CONCATENATE", "CONTAINSSTRING", "USERNAME", "USERPRINCIPALNAME",
}

# Every function the compiler accepts, exposed for documentation and tooling.
SUPPORTED_FUNCTIONS = sorted(
    _AGG_FUNCS | _TIME_FUNCS | _PURE_FUNCS
    | {"ALL", "REMOVEFILTERS", "ALLEXCEPT", "KEEPFILTERS", "FILTER", "RELATED",
       "VALUES", "DISTINCT", "SUMMARIZE", "TOPN", "USERELATIONSHIP", "DATESBETWEEN",
       "ISINSCOPE", "ISFILTERED", "ALLSELECTED", "TREATAS", "ADDCOLUMNS", "CROSSJOIN",
       "SELECTEDMEASURENAME", "ISSELECTEDMEASURE", "SELECTEDMEASUREFORMATSTRING"}
)


def _k(name: str) -> str:
    return name.casefold()


def _indent(text: str, n: int = 2) -> str:
    pad = " " * n
    return "\n".join(pad + line for line in text.split("\n"))
