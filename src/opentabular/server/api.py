"""Request and response shapes of the query endpoints, shared by the HTTP handler."""
from __future__ import annotations

import datetime as dt
import time
from decimal import Decimal
from typing import Any

from opentabular.engine import Query
from opentabular.project import Project
from opentabular.security import Identity

MAX_ROWS = 5000


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    return v


def run_query(project: Project, body: dict, allow_adhoc: bool, identity: Identity | None = None) -> dict:
    def pick(*names: str, default=None):
        for n in names:
            if n in body and body[n] is not None:
                return body[n]
        return default

    limit = pick("limit")
    limit = MAX_ROWS if limit is None else max(0, min(int(limit), MAX_ROWS))
    q = Query(
        measures=list(pick("measures", default=[])),
        group_by=list(pick("group_by", "groupBy", default=[])),
        filters=list(pick("filters", default=[])),
        order_by=list(pick("order_by", "orderBy", default=[])),
        limit=limit + 1,
    )
    started = time.perf_counter()
    result = project.run(q, allow_adhoc_measures=allow_adhoc, identity=identity)
    return {
        "columns": [
            {"name": c.name, "kind": c.kind, "format": c.format_string, "source": c.source,
             "trust": c.trust, "owner": c.owner}
            for c in result.meta
        ],
        "rows": [[_jsonable(v) for v in r] for r in result.rows[:limit]],
        "truncated": len(result.rows) > limit,
        "sql": result.sql,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


def run_dax(project: Project, body: dict, allow_adhoc: bool, identity: Identity | None = None) -> dict:
    """Answer in the shape of Power BI's executeQueries REST API, so a client
    written for that API can be pointed here. Only the DAX query shapes listed
    in opentabular.dax.query are accepted."""
    queries = body.get("queries")
    if queries is None and "query" in body:
        queries = [{"query": body["query"]}]
    if not isinstance(queries, list) or not queries:
        raise ValueError('expected {"queries": [{"query": "EVALUATE ..."}]}')
    results = []
    for item in queries:
        result = project.run_dax(str(item["query"]), allow_adhoc, identity)
        rows = [dict(zip(result.columns, (_jsonable(v) for v in r))) for r in result.rows[:MAX_ROWS]]
        results.append({"tables": [{"rows": rows}], "sql": result.sql})
    return {"results": results}
