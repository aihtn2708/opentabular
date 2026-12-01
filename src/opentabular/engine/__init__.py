"""The query engine: DAX measures compiled to SQL and run on a database.

    compiler     QueryCompiler: state, entry points, parsing, name resolution
    common       errors, the semantic query, shared data structures
    expressions  measures walked under a filter context
    filters      CALCULATE arguments and the filter context
    timeintel    time intelligence
    iterators    iterators, level of detail, context transition
    rows         row-level expressions and pure scalar functions
    calcgroups   calculation groups
    leaves       aggregates compiled to grouped SELECTs
    assembly     the final statement
    dialect      SQL for DuckDB; transpile: other databases
    connections  running SQL on DuckDB, PostgreSQL, Snowflake, BigQuery
    lineage      what a measure is built from
"""
from opentabular.engine.common import (  # noqa: F401
    SUPPORTED_FUNCTIONS,
    CompiledQuery,
    CompileError,
    OutputColumn,
    Query,
    UnsupportedError,
)
from opentabular.engine.compiler import QueryCompiler, compile_query  # noqa: F401
