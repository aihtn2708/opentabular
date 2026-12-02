# OpenTabular

An open-source semantic layer built on **TMDL** and **DAX**.

OpenTabular reads a semantic model written in TMDL (the text format Power BI and Fabric
use for models), compiles its DAX measures to SQL, and runs them on your own database.
The same model then serves three purposes:

| Trend | What OpenTabular gives you |
| --- | --- |
| **Semantic layer** | One definition of every metric: tables, relationships and DAX measures in `.tmdl` files |
| **Analytics as code** | The model lives in git; `otab validate` and `otab test` check it in CI |
| **Self-service AI** | An MCP server lets AI agents query measures by name; the compiler writes the SQL |
| **Data apps** | `otab serve` gives a metrics explorer and hosts HTML apps that query measures through a small JavaScript client |
| **Security** | Row-level security roles written in TMDL apply to every query; each person signs in with their own account |
| **Self-service BI** | Add CSV, Excel or Parquet files from the browser, edit measures, build dashboards with slicers and cross-filtering, and ask questions in plain language |

Every number carries its working: definition, owner, trust level, lineage and the SQL that ran.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.png">
  <img src="docs/images/dashboard-light.png" alt="A sales dashboard with revenue, margin, orders and customers, a monthly revenue line, revenue by category and country, and top products, filtered to Bikes by clicking its bar.">
</picture>

*A dashboard built without code. Clicking Bikes filters every other tile.*

> **Status: prototype (0.6).** A documented subset of DAX is compiled (104 functions). It runs on DuckDB and
> PostgreSQL; Snowflake and BigQuery connections exist but have not been run against live accounts.
> "OpenTabular" is a working name. The project is not affiliated with Microsoft.

## Start from your own files

Everything below runs on a laptop with no paid service: DuckDB reads the files,
and questions are answered without an AI model unless you connect one
(a local model through Ollama works).

```bash
pip install "opentabular[excel] @ git+https://github.com/aihtn2708/opentabular"
otab serve -p my-model          # a new, empty project; open http://127.0.0.1:7979/data
```

Drop files on the Data page, or from the command line:

```bash
otab add-data sales.csv products.xlsx customers.parquet -p my-model
```

```
table      'Sales' from data/sales.csv: 720 rows, 8 columns
table      'Products' from data/products__sheet1.csv: 9 rows, 6 columns, key Product Key
relates    'Sales'[Product Key] -> 'Products'[Product Key]
relates    'Sales'[Order Date] -> 'Date'[Date]
calendar   'Date' covers the date columns
measures   [Sales Rows], [Total Quantity], [Average Unit Price], ...
```

Each file (each sheet of a workbook) becomes a TMDL table with friendly column names.
Keys are found from unique identifier columns, relationships from matching column names
whose values fit, and a calendar table is generated for the date columns so time
intelligence works. Starter measures count rows, sum quantities and average prices and
rates. All of it is ordinary TMDL you can edit, review in git, or open in Power BI tooling.

Then, in the browser:

![The Data page: the model's tables, with a DAX measure open for editing and its total previewed before saving.](docs/images/data.png)

- **Data**: tables, row counts, relationships; add and change measures with a DAX editor
  that previews the total and refuses a formula that does not compile.
- **Explore**: ask "top 5 products by revenue in 2024", or pick measures and columns.
  Add the view to a dashboard in one click.
- **Dashboards**: number, line, bar and table tiles; slicers; click a bar, point or row to
  filter the other tiles. Dashboards are YAML files in `dashboards/`, checked by
  `otab validate`.

More in [Self-service BI](docs/self-service.md).

To run it for a team on your own servers (Docker Compose with HTTPS, a Linux
service, or Kubernetes), see [SELF-HOSTING.md](SELF-HOSTING.md).

## Quick start with the example

```bash
pip install -e ".[dev]"

otab validate -p examples/sales          # parse the model, compile every measure
otab query -p examples/sales \
     -m "Total Sales" -m "Sales LY" -m "Sales YoY %" \
     -g "'Date'[Year]"
```

```
Year  Total Sales   Sales LY  Sales YoY %
----  -----------  ---------  -----------
2023    91,869.85
2024    108,265.9  91,869.85       0.1785
```

The measures come from `examples/sales/definition/tables/Sales.tmdl`:

```tmdl
table Sales

	/// Revenue after discount.
	measure 'Total Sales' = SUMX(Sales, Sales[Quantity] * Sales[Unit Price] * (1 - Sales[Discount]))
		formatString: #,##0.00

	/// Revenue in the same period one year earlier.
	measure 'Sales LY' = CALCULATE([Total Sales], SAMEPERIODLASTYEAR('Date'[Date]))

	/// Revenue growth against the same period one year earlier.
	measure 'Sales YoY %' =
			VAR Prev = [Sales LY]
			RETURN
				DIVIDE([Total Sales] - Prev, Prev)
		formatString: 0.0%
```

`otab sql` prints the SQL instead of running it.

## A project

```
examples/sales/
├── opentabular.yml          # connection + where each table's data lives
├── definition/              # the TMDL model, same layout Power BI writes
│   ├── model.tmdl
│   ├── relationships.tmdl
│   └── tables/Sales.tmdl, Product.tmdl, Customer.tmdl, Date.tmdl
├── tests/metrics.yml        # metric tests
├── apps/revenue.html        # a data app, served at /apps/revenue
└── data/*.csv               # example data
```

```yaml
# opentabular.yml
model: definition
connection:
  type: duckdb
  database: ":memory:"
sources:
  Sales: data/sales.csv                       # a file, exposed as a view
  Product: {table: analytics.dim_product}     # or an existing relation
```

Tables without a `sources` entry are read from the relation named in their TMDL entity
partition (`schemaName`.`entityName`). Column names map through `sourceColumn`.

## Commands

| Command | Purpose |
| --- | --- |
| `otab init [dir]` | Create a starter project: model, data, a metric test, an app, agent instructions |
| `otab add-data <files>` | Add CSV, Excel or Parquet files as tables, with relationships, a calendar and starter measures |
| `otab ask <question>` | Answer a question in plain language with the model's measures |
| `otab validate [--check-sources] [--strict]` | Parse the TMDL, compile every measure, report errors and unsupported DAX. `--check-sources` also checks bound columns against the database |
| `otab describe [--json]` | Catalogue of tables, columns, measures and relationships |
| `otab search <words>` | Find measures and columns by name or description |
| `otab lineage <measure>` | What a measure is built from, down to source columns, and what depends on it |
| `otab query -m … -g … -f …` | Run a semantic query: measures, group-by columns, filters |
| `otab dax "EVALUATE …"` | Run a DAX query |
| `otab sql -m … -g … -f … [--dialect]` | Print the compiled SQL |
| `otab test` | Run the metric tests in `tests/*.yml` |
| `otab serve` | Explorer, dashboards, data page, data apps and HTTP API on http://127.0.0.1:7979/ |
| `otab mcp` | Serve the model to AI clients over MCP (stdio) |
| `otab agent setup` | Write `AGENTS.md` and skills that teach coding agents to model and build apps |
| `otab user add/list/password/remove` | Manage the people who can sign in (kept in `users.yml`, out of git) |
| `otab hash-password` | Make a password hash for a user in `opentabular.yml` |
| `otab functions` | List supported DAX functions |

Filters are DAX conditions on one column: `-f "'Date'[Year] = 2024"`,
`-f 'Product[Color] IN {"Red", "Blue"}'`. `-m` also accepts an ad-hoc measure,
`-m "Units = SUM(Sales[Quantity])"`, for exploration from the CLI. `query`, `sql`, `dax` and
`mcp` take `--role` and `--user` to run as a viewer with that security role.

## Explorer and data apps

![The explorer: the question "top 5 products by revenue in 2024" read as Total Sales by Product for 2024, with a bar chart, a table, and the measure's definition, owner and SQL.](docs/images/explore.png)

*A question in plain language becomes a query on the model's own measures. The panel on
the right shows how each number is calculated.*

```bash
otab serve -p examples/sales
# Explorer:  http://127.0.0.1:7979/
# App:       http://127.0.0.1:7979/apps/revenue
```

The explorer lets you pick measures and columns, charts the result, and shows how each
number is calculated. A data app is one HTML file in `apps/`. It loads `/sdk.js` and asks
for measures by name:

```html
<div id="trend"></div>
<div id="inspect"></div>
<script src="/sdk.js"></script>
<script>
  (async () => {
    const result = await otab.query({
      measures: ['Total Sales', 'Sales LY'],
      groupBy: ["'Date'[Year Month]"],
      filters: [{ column: "'Date'[Year]", op: '=', value: 2024 }],
    });
    otab.line(document.getElementById('trend'), result);       // also bars, table, tile
    otab.inspect(document.getElementById('inspect'), result);  // definitions, lineage, SQL
  })();
</script>
```

The page never sends SQL or DAX, and ad-hoc measures are refused unless the server is
started with `--allow-adhoc`. The model reloads when a `.tmdl` or `.yml` file changes.
The server binds to localhost by default. To listen on a public address it requires a
shared password (`OTAB_PASSWORD`); see [DEPLOY.md](DEPLOY.md) for a free hosted test
deployment.

HTTP API: `GET /api/model`, `POST /api/query`, `POST /api/dax`, `POST /api/ask`,
`GET /api/measures/<name>`, `GET /api/search?q=`, `GET /api/dashboards`,
`POST /api/dashboards/<name>/run`, `GET /api/values?column=`. Editors also have
`POST /api/data/upload`, `POST /api/measures` and `POST /api/dashboards/<name>`; the full
list is at the top of `src/opentabular/server/app.py`.

## DAX queries

Clients that already write DAX can send a query instead of a list of measures:

```
$ otab dax -p examples/sales 'EVALUATE TOPN(3,
      SUMMARIZECOLUMNS(Product[Product], TREATAS({2024}, Date[Year]), "Revenue", [Total Sales]),
      [Revenue], DESC)'
Product[Product]  [Revenue]
----------------  ---------
Trail 700            35,190
Trail 500            20,709
City Cruiser         11,421
```

Accepted shapes: `SUMMARIZECOLUMNS`, `ROW`, `{ expression }`, `VALUES(column)`, each optionally
inside `TOPN` or `CALCULATETABLE`, with `DEFINE MEASURE` and `ORDER BY`. `POST /api/dax` takes
`{"queries": [{"query": "EVALUATE ..."}]}` and answers in the shape of Power BI's executeQueries
REST API (`results[].tables[].rows[]`). On the server only model measures may be requested
(`"Revenue", [Total Sales]`); expressions written in the query and `DEFINE MEASURE` need
`--allow-adhoc`. This is not the XMLA protocol, so Power BI Desktop and Excel cannot connect to it.

## Security

Roles are part of the model, as in Power BI:

```tmdl
role 'Vietnam Sales'
	modelPermission: read

	tablePermission Customer = Customer[Country] = "Vietnam"
```

Who holds which role is deployment configuration, managed with `otab user`:

```bash
otab user add alice --role "Vietnam Sales"     # asks for a password
otab user add owner --admin                    # no row restriction
otab user add lan --role "Vietnam Sales" --editor   # may also change data, measures, dashboards
```

The accounts go to `users.yml` in the project (named by `security.users_file` in
`opentabular.yml`), which is listed in `.gitignore` so password hashes stay out of git.
Accounts can also be written by hand under `security.users`, with hashes from
`otab hash-password`.

- A role's filter reaches fact tables through relationships, and is added beneath the DAX,
  so `ALL()`, `REMOVEFILTERS()` and `CALCULATE` cannot remove it.
- Several roles combine as in Power BI: per table, a person sees the rows any of their roles
  allows; a role with no filter on a table allows all of its rows.
- `USERNAME()` in a filter is the signed-in name, for per-person rules.
- A signed-in user with no role sees nothing when the model defines roles.
- Preview a role without accounts: `otab serve --role "Vietnam Sales"`, or
  `otab query --role "Vietnam Sales" -m "Total Sales"`. Metric tests take `roles:` too.

Roles can also hide objects, as in Power BI's object-level security:

```tmdl
role 'No Costs'
	modelPermission: read

	tablePermission Product

		columnPermission 'Unit Cost'
			metadataPermission: none
```

A hidden table or column behaves as if it did not exist for that person: queries and
measures that use it fail, and the catalogue, search and MCP tools leave it out, together
with the measures built on it. Calculated columns and row filters still use it, because the
model computes them. An object is hidden only if every role the person holds hides it.

Not covered: sign-in through an
identity provider.

## Calculation groups

A calculation group in TMDL applies one expression to whichever measure is shown:

```tmdl
table 'Time Intelligence'

	calculationGroup

		calculationItem Current = SELECTEDMEASURE()

		calculationItem YTD = CALCULATE(SELECTEDMEASURE(), DATESYTD('Date'[Date]))

		calculationItem PY = CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR('Date'[Date]))

	column Comparison
		dataType: string
		sourceColumn: Name

	partition 'Time Intelligence' = calculationGroup
```

```
$ otab query -p examples/sales -m "Total Sales" -g "'Time Intelligence'[Comparison]" -f "'Date'[Year] = 2024"
Comparison  Total Sales
----------  -----------
Current       108,265.9
PY            91,869.85
YTD           108,265.9
YoY %            0.1785
```

Grouping by the item column shows every item; a filter on it applies one item. Items are
applied once, to the measure asked for; see [DAX coverage](docs/dax-coverage.md) for the
details that differ from Power BI.

## Databases

```yaml
connection:
  type: postgres            # duckdb (default), postgres, snowflake, bigquery
  dsn_env: DATABASE_URL     # name of the environment variable holding the connection string
sources:
  Sales: {table: analytics.fact_sales}
```

The compiler writes DuckDB SQL and translates it for the target database. PostgreSQL is tested:
every measure of the two test models returns the same numbers as on DuckDB. Snowflake and
BigQuery use the same path (`pip install "opentabular[snowflake]"` or `[bigquery]`) but have
not been run against a live account, so expect to fix details. File sources (`.csv`,
`.parquet`) work with DuckDB only.

## Trust and lineage

Each measure in a result is labelled:

| Level | Meaning |
| --- | --- |
| certified | Defined in the model, and marked `annotation Endorsement = Certified` |
| governed | Defined in the model, so reviewed with it |
| ad hoc | Written in the query; not in the model |

An owner is recorded with `annotation Owner = Finance` on the measure. Both annotations
are plain TMDL, so Power BI keeps them when it round-trips the model. Lineage is derived
from the DAX itself:

```
$ otab lineage -p examples/sales "Gross Margin %"
[Gross Margin %]  trust: governed  owner: Finance
Built from measures: [Gross Margin], [Total Sales], [Total Cost]
Columns
  'Sales'[Quantity]  <-  sales.quantity
  'Product'[Unit Cost]  <-  product.unit_cost
  ...
```

## Analytics as code

Metric tests pin the result of a semantic query, so a change that moves a number fails
the build:

```yaml
# tests/metrics.yml
tests:
  - name: revenue and orders by year
    query:
      measures: [Total Sales, Orders]
      group_by: ["'Date'[Year]"]
    expect:
      tolerance: 0.005
      rows:
        - {Year: 2023, Total Sales: 91869.85, Orders: 205}
        - {Year: 2024, Total Sales: 108265.90, Orders: 215}
```

`.github/workflows/ci.yml` runs `otab validate`, `otab test` and the unit tests on every
pull request.

## Self-service AI

`otab mcp -p <project>` starts an MCP server with four tools:

- `describe_model`: tables, columns, measures and their descriptions (`///` comments in TMDL)
- `search_model`: find measures and columns by words
- `query`: measures by name, grouped and filtered by model columns; returns rows, each
  measure's trust level and owner, and the SQL
- `explain_measure`: the DAX behind a number, its owner, and its lineage

The agent never writes SQL or DAX, and ad-hoc measures are rejected on this interface, so
every number it reports comes from a definition in the repository. Example client
configuration:

```json
{
  "mcpServers": {
    "sales-model": {
      "command": "otab",
      "args": ["mcp", "--project", "/path/to/examples/sales"]
    }
  }
}
```

For coding agents that edit the repository (Claude Code, Codex, Cursor), `otab agent setup`
writes an `AGENTS.md` and two skills: one for modelling in TMDL and DAX, one for building
data apps. They tell the agent to put every metric in the model, to run `otab validate`
and `otab test` after each change, and to include an inspect panel in every app.

## Python API

```python
from opentabular import Project, Query

project = Project.load("examples/sales")
result = project.run(Query(
    measures=["Total Sales", "Gross Margin %"],
    group_by=["Product[Category]"],
    filters=["'Date'[Year] = 2024"],
))
print(result.columns, result.rows)
print(result.sql)
```

## How DAX becomes SQL

A semantic query behaves like `SUMMARIZECOLUMNS`: group-by columns and filters form the
filter context, and each measure is evaluated in it.

1. The compiler walks each measure while tracking the filter context. `CALCULATE`
   produces a modified context for the expression inside it.
2. Each aggregation becomes a *leaf*: one aggregate, over one base table, under one
   context. Identical leaves are shared across measures.
3. Each leaf compiles to one `SELECT … GROUP BY` over the base table joined to the
   dimensions it needs. Joins are many-to-one only, so rows never fan out.
4. Leaves are joined on the group-by keys they share, and the measure arithmetic runs on
   top. A leaf that removed a filter, such as `ALL(Product)`, has fewer keys, which is
   how a share-of-total is computed.

Time intelligence joins each fact date to the dates of the outer context, shifted or as
a range. Iterating the values of a column, as in
`AVERAGEX(VALUES('Date'[Year Month]), [Total Sales])`, compiles to an inner query at the
finer grain that is then aggregated to the grain of the report. See [docs/dax-coverage.md](docs/dax-coverage.md) for the supported functions
and for the places where results can differ from Power BI.

## Limits of the prototype

- DuckDB and PostgreSQL are tested. Snowflake and BigQuery connections, and
  `otab sql --dialect` for other databases, produce SQL that has not been executed there.
- Not compiled yet: window functions (`OFFSET`, `INDEX`, `WINDOW`), `LOOKUPVALUE`,
  bidirectional and many-to-many relationships, calculated tables, more than one calculation
  group in a query. The full list is in [DAX coverage](docs/dax-coverage.md). Unsupported DAX
  is rejected with an "unsupported" message, never silently miscompiled.
- No Power BI engine was available to compare against. Results are checked against
  hand-calculated values, hand-written SQL, and DuckDB against PostgreSQL, not against
  Power BI itself.
- No export to Open Semantic Interchange yet.
- Sign-in is HTTP Basic with accounts in a file. There is no single sign-on; an
  authenticating proxy can be added in front (see SELF-HOSTING.md).
- One server process per project: the project is files on one disk.
- The keyword question reader understands English and the names in your model; it does not
  understand relative dates such as "last quarter". A connected AI model reads freer
  phrasing. `sortByColumn` is not applied yet, so a month-name column sorts alphabetically;
  use a `Year Month` column for time order.
- Adding files works for DuckDB projects. For a warehouse, bind tables in `opentabular.yml`.

## Related projects

[anfra](https://anfra.ai/) is an open-source BI engine from the Holistics team with its
own modelling and query languages (AML and AQL), a JavaScript SDK, an MCP server and
eight supported warehouses. It is far more complete than this prototype. OpenTabular
exists for teams whose metrics are already written in DAX and TMDL: it reads those files
as they are. [Sidemantic](https://github.com/sidequery/sidemantic) imports TMDL among
many other formats.

## Development

```bash
pip install -e ".[dev]"
pytest
```

## Maintainer

OpenTabular is maintained by [@aihtn2708](https://github.com/aihtn2708). Contributions are
welcome: see [CONTRIBUTING.md](CONTRIBUTING.md), and open an issue or a pull request.

## Licence

Apache-2.0. DAX, TMDL, Power BI and Microsoft Fabric are Microsoft technologies; this is
an independent implementation.
