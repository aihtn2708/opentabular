# Self-service BI

OpenTabular lets people who do not write code bring their data, define measures, build
dashboards and ask questions, while everything they make stays in the project as text
files that can be reviewed and versioned like code.

It needs no paid service. A complete setup is:

| Part | Free option |
| --- | --- |
| Engine | DuckDB, built in, reading CSV and Parquet files |
| Questions | The built-in keyword reader, or a local model with [Ollama](https://ollama.com) |
| Hosting for a team | A free web service, see [DEPLOY.md](../DEPLOY.md) |
| History and review | A git repository |

## Bring your own data

`otab serve -p <folder>` on a folder that does not exist yet (or is empty) starts an
empty project. Open `/data` and drop files, or run `otab add-data <files> -p <folder>`.

| Input | Becomes |
| --- | --- |
| `sales.csv`, `sales.tsv`, `sales.parquet` | table `Sales`, file copied to `data/` |
| `budget.xlsx` with sheets `2024` and `2025` | tables `2024` and `2025` (one CSV per sheet in `data/`) |
| column `order_date` | column `Order Date`, `sourceColumn: order_date` |
| a unique `id`, `key`, `code` or `sku` column | `isKey` |
| `Sales[Product Key]` whose values are found in `Product[Product Key]` (90% or more) | relationship from Sales to Product |
| any date column | a relationship to a generated `Date` table (whole years, regenerated when later files extend the range); only the first date column of a table is active, the others are inactive for `USERELATIONSHIP` |
| every table | `[<Table> Rows] = COUNTROWS(<Table>)` |
| numeric columns that are not identifiers or periods | `[Total <Column>] = SUM(...)`, or `[Average <Column>] = AVERAGE(...)` for prices, rates, discounts, scores and ages |

Uploads are refused when the file has no data rows or cannot be read, and the project
files are put back as they were when anything fails.

## Measures from the browser

The Data page lists every measure with its formula. Pick one to change it, or write a new
one. *Preview total* runs the formula over all the data before saving. *Save* writes the
measure into the table's `.tmdl` file, in place, and keeps it only if the model still loads
and the measure compiles. A measure other measures depend on cannot be renamed or deleted.

## Dashboards

A dashboard is a YAML file in `dashboards/`:

```yaml
title: Sales overview
filters:                       # slicers shown above the tiles
  - "'Date'[Year]"
  - Product[Category]
tiles:
  - title: Revenue
    type: number               # number | line | bar | table
    measures: [Total Sales]
  - title: Revenue by month
    type: line
    measures: [Total Sales]
    group_by: ["'Date'[Year Month]"]
    layout: {x: 0, y: 3, w: 12, h: 7}   # column, row, width, height on a 12-column grid
  - title: Top products
    type: table
    measures: [Total Sales, Gross Margin %]
    group_by: [Product[Product]]
    order_by: [Total Sales desc]
    limit: 10
    filters: ['Product[Category] = "Bikes"']   # this tile only
```

`layout` places a tile on a grid of 12 columns and rows of 40 pixels, counted from 0
at the top left. In edit mode, drag a tile by its title to move it and by its bottom-right
corner to resize it; the other tiles make room, and gaps above a tile close up. With the
keyboard, focus a tile's ⠿ button and use the arrow keys to move it, or Shift and the
arrow keys to resize it. Saving writes the new layouts. Tiles without a layout, and
dashboards written with the older `width: 1..4`, are placed in order in the first free
space. On narrow screens the tiles stack in reading order.

On the page, slicers filter every tile. Clicking a bar, a point or a table row filters the
other tiles and marks the value in the clicked tile. Selections are kept in the address,
so a filtered view can be shared as a link. Dashboards can be built entirely in the
browser (*New dashboard*, *Add tile*), or from the explorer with *Add to dashboard*.
Saving checks that every tile and slicer compiles, and `otab validate` repeats the check,
so a renamed measure breaks the build rather than a dashboard.

## Questions in plain language

`otab ask "top 5 products by revenue in 2024"`, the box at the top of the explorer, or
`POST /api/ask {"question": "..."}`. The answer always says how the question was read:

```
Read as: Total Sales by Product, where 'Date'[Year] = 2024, largest first, first 5
```

A question becomes a semantic query, never SQL or new DAX, so it can use only the measures
the model defines and it obeys row-level and object-level security.

The keyword reader is built in and needs nothing else. It recognises measure and column
names and descriptions, a few common synonyms (revenue, profit, units, clients), the
values of text columns ("bikes", "Vietnam"), years, "by/per/each/which", time words
("monthly", "trend") and "top/bottom N".

To read freer phrasing, connect a model behind any OpenAI-compatible API:

```yaml
# opentabular.yml
ai:
  base_url: http://localhost:11434/v1   # Ollama on this machine
  model: llama3.1
  # api_key_env: GROQ_API_KEY           # only for services that need a key
```

or set `OTAB_AI_BASE_URL`, `OTAB_AI_MODEL` and `OTAB_AI_KEY`. The model receives the names
and descriptions of the measures and columns the asker may see, and up to 30 values of
each short text column; it receives no other data. Its answer must name existing measures
and compile; if not, it is told why and gets one more try, after which the keyword reader
answers and says so.

## Who can change what

| Person | Can view and ask | Can add data, edit measures and dashboards |
| --- | --- | --- |
| Anyone, on a server without sign-in (localhost) | yes | yes |
| Shared-password sign-in (`OTAB_PASSWORD`) | yes | yes |
| `security.users` entry with `admin: true` | yes, all rows | yes |
| `security.users` entry with `editor: true` | yes, rows allowed by their roles | yes |
| other `security.users` entries | yes, rows allowed by their roles | no |
| `otab serve --role ...` preview | as that role | no |

```yaml
security:
  users:
    - name: lan
      password_hash: pbkdf2_sha256$600000$...   # otab hash-password
      roles: [Vietnam Sales]
      editor: true
```
