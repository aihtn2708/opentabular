"""OpenTabular: an open semantic layer built on TMDL and DAX.

Packages:
    model        TMDL parsing, the in-memory model, edits to TMDL files
    dax          DAX lexer, parser and query (EVALUATE) parser
    engine       DAX-to-SQL compiler, SQL dialects, database connections, lineage
    selfservice  data import, browser edits, dashboards, questions in plain language
    server       HTTP server, web pages, MCP server
    admin        user accounts and the git history of browser changes
    cli          the `otab` command
"""

__version__ = "0.6.0"

from opentabular.engine import (  # noqa: E402
    SUPPORTED_FUNCTIONS,
    CompiledQuery,
    CompileError,
    Query,
    QueryCompiler,
    UnsupportedError,
    compile_query,
)
from opentabular.model import Column, Measure, Model, ModelError, Relationship, Table  # noqa: E402
from opentabular.model.tmdl import TmdlError, load_model, parse_tmdl  # noqa: E402
from opentabular.project import Project, ProjectError, Result  # noqa: E402

__all__ = [
    "Column", "CompileError", "CompiledQuery", "Measure", "Model", "ModelError", "Project",
    "ProjectError", "Query", "QueryCompiler", "Relationship", "Result", "SUPPORTED_FUNCTIONS",
    "Table", "TmdlError", "UnsupportedError", "compile_query", "load_model", "parse_tmdl",
    "__version__",
]
