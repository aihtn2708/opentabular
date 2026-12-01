# Contributing

## Where things are

| Package | What it does |
| --- | --- |
| `opentabular.model` | TMDL parsing (`tmdl`), the in-memory model (`objects`), edits to TMDL files (`edit`) |
| `opentabular.dax` | DAX lexer, parser and the EVALUATE query parser |
| `opentabular.engine` | The DAX-to-SQL compiler and what runs its SQL; see below |
| `opentabular.project` | A project folder: model + `opentabular.yml` + database connection |
| `opentabular.security` | Roles, row- and object-level security, password hashes |
| `opentabular.selfservice` | Data import, browser edits, dashboards, questions in plain language |
| `opentabular.server` | The HTTP server (`app`, `api`, `auth`, `holder`), the web pages (`web/`), the MCP server |
| `opentabular.admin` | User accounts and the git history of browser changes |
| `opentabular.cli` | The `otab` command, one module per group of commands |
| `deploy/` | Docker, Compose, systemd and Kubernetes files; see SELF-HOSTING.md |

`engine.compiler.QueryCompiler` holds the compiler's state and entry points. Its methods
are grouped by concern into mixins: `expressions` (measures walked under a filter
context), `filters` (CALCULATE arguments), `timeintel`, `iterators` (SUMX, RANKX, context
transition), `rows` (row-level and pure scalar functions), `calcgroups`, `leaves`
(aggregates compiled to grouped SELECTs) and `assembly` (the final statement). Shared
data structures and function tables are in `engine.common`.

## Adding DAX coverage

The fastest way to help is to add DAX coverage, one function at a time.

1. Add the function to the engine module for its kind (a pure function in
   `engine/rows.py`, a time-intelligence function in `engine/timeintel.py`, and so on),
   and list it in the function tables in `engine/common.py`.
2. Add a test with a hand-calculated expected value to `tests/test_compiler.py`, and,
   if it touches joins or time, a comparison against hand-written SQL in
   `tests/test_differential.py`.
3. Document it in `docs/dax-coverage.md`, including any difference from Power BI.

A function that cannot be translated faithfully must raise `UnsupportedError`. Returning
a number that Power BI would not return is a bug; refusing to compile is not.

## Checks

```bash
pip install -e ".[dev]"
pytest                 # OTAB_TEST_POSTGRES_DSN=postgresql://... also runs the PostgreSQL tests
ruff check src tests
mypy
```

CI runs all three, and builds and checks the Docker image and deployment files.
