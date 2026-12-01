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

from opentabular.engine import (
    SUPPORTED_FUNCTIONS,
    CompiledQuery,
    CompileError,
    Query,
    QueryCompiler,
    UnsupportedError,
    compile_query,
)
from opentabular.model import Column, Measure, Model, ModelError, Relationship, Table
from opentabular.model.tmdl import TmdlError, load_model, parse_tmdl
from opentabular.project import Project, ProjectError, Result

__all__ = [
    "SUPPORTED_FUNCTIONS",
    "Column",
    "CompileError",
    "CompiledQuery",
    "Measure",
    "Model",
    "ModelError",
    "Project",
    "ProjectError",
    "Query",
    "QueryCompiler",
    "Relationship",
    "Result",
    "Table",
    "TmdlError",
    "UnsupportedError",
    "__version__",
    "compile_query",
    "load_model",
    "parse_tmdl",
]
