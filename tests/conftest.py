"""Shared fixtures.

`tiny` is a hand-checkable project: eight sales rows whose totals are worked
out in comments in test_compiler.py. `sales` is the bundled example project.
"""
from pathlib import Path

import pytest

from opentabular import Project

ROOT = Path(__file__).resolve().parents[1]

TINY_TMDL = """
table Sales

\tmeasure Total = SUMX(Sales, Sales[Qty] * Sales[Price])
\tmeasure Qty = SUM(Sales[Qty])
\tmeasure 'Avg Qty' = AVERAGE(Sales[Qty])
\tmeasure Online = CALCULATE([Total], Sales[Channel] = "Online")
\tmeasure 'Not Online' = [Total] - [Online]
\tmeasure 'Share of Products' = DIVIDE([Total], CALCULATE([Total], ALL(Product)))
\tmeasure Red = CALCULATE([Total], Product[Color] = "Red")
\tmeasure 'Red Kept' = CALCULATE([Total], KEEPFILTERS(Product[Color] = "Red"))
\tmeasure 'Products Sold' = DISTINCTCOUNT(Sales[ProductKey])
\tmeasure 'Big Lines' = COUNTROWS(FILTER(Sales, Sales[Qty] >= 5))
\tmeasure LY = CALCULATE([Total], SAMEPERIODLASTYEAR('Date'[Date]))
\tmeasure 'YoY %' =
\t\t\tVAR Prev = [LY]
\t\t\tRETURN DIVIDE([Total] - Prev, Prev)
\tmeasure 'Prev Month' = CALCULATE([Total], DATEADD('Date'[Date], -1, MONTH))
\tmeasure YTD = TOTALYTD([Total], 'Date'[Date])
\tmeasure 'YTD LY' = CALCULATE([YTD], SAMEPERIODLASTYEAR('Date'[Date]))
\tmeasure 'Rolling 3M' = CALCULATE([Total], DATESINPERIOD('Date'[Date], MAX('Date'[Date]), -3, MONTH))
\tmeasure Cumulative = CALCULATE([Total], FILTER(ALL('Date'), 'Date'[Date] <= MAX('Date'[Date])))
\tmeasure 'All Dates' = CALCULATE([Total], ALL('Date'))
\tmeasure 'Product Count' = COUNTROWS(Product)
\tmeasure 'Red Var' =
\t\t\tVAR c = "Red"
\t\t\tRETURN CALCULATE([Total], Product[Color] = c)
\tmeasure 'Loop A' = [Loop B] + 1
\tmeasure 'Loop B' = [Loop A] + 1
\tmeasure Transition = SUMX(VALUES(Product[Category]), [Total])
\tmeasure Shipped = CALCULATE([Total], USERELATIONSHIP(Sales[ShipDate], 'Date'[Date]))
\tmeasure Rank = RANKX(ALL(Product[Name]), [Total])
\tmeasure 'Amount Sum' = SUM(Sales[Amount])
\tmeasure Goal = SUM(Target[Goal])

\tcolumn SaleDate
\t\tdataType: dateTime
\t\tsourceColumn: sale_date
\tcolumn ProductKey
\t\tdataType: int64
\t\tsourceColumn: product_key
\tcolumn Qty
\t\tdataType: int64
\t\tsourceColumn: qty
\tcolumn Price
\t\tdataType: double
\t\tsourceColumn: price
\tcolumn Channel
\t\tdataType: string
\t\tsourceColumn: channel
\tcolumn ShipDate
\t\tdataType: dateTime
\t\tsourceColumn: ship_date
\tcolumn Amount = Sales[Qty] * Sales[Price]
\t\tdataType: double
\tcolumn Category = RELATED(Product[Category])
\t\tdataType: string

table Product

\tcolumn ProductKey
\t\tdataType: int64
\t\tisKey
\t\tsourceColumn: product_key
\tcolumn Tone = IF(Product[Color] = "Red", "Warm", "Cool")
\t\tdataType: string
\tcolumn Name
\t\tdataType: string
\t\tsourceColumn: name
\tcolumn Category
\t\tdataType: string
\t\tsourceColumn: category
\tcolumn Color
\t\tdataType: string
\t\tsourceColumn: color

table Date

\tcolumn Date
\t\tdataType: dateTime
\t\tsourceColumn: d
\tcolumn Year
\t\tdataType: int64
\t\tsourceColumn: y
\tcolumn MonthNo
\t\tdataType: int64
\t\tsourceColumn: m

/// Calculation group: each item rewrites whatever measure is shown.
table 'Time Calc'

\tcalculationGroup
\t\tprecedence: 1

\t\tcalculationItem Current = SELECTEDMEASURE()
\t\t\tordinal: 0

\t\tcalculationItem PY = CALCULATE(SELECTEDMEASURE(), SAMEPERIODLASTYEAR('Date'[Date]))
\t\t\tordinal: 1

\t\tcalculationItem YTD =
\t\t\t\tCALCULATE(SELECTEDMEASURE(), DATESYTD('Date'[Date]))
\t\t\tordinal: 2

\t\tcalculationItem Double = SELECTEDMEASURE() * 2
\t\t\tordinal: 3

\t\tcalculationItem Weighted = IF(SELECTEDMEASURENAME() = "Qty", SELECTEDMEASURE() * 10, SELECTEDMEASURE())
\t\t\tordinal: 4

\tcolumn Item
\t\tdataType: string
\t\tsourceColumn: Name
\t\tsortByColumn: Ordinal

\tcolumn Ordinal
\t\tdataType: int64
\t\tsourceColumn: Ordinal

\tpartition 'Time Calc' = calculationGroup

/// Sales goals per channel. Not related to any table (for TREATAS).
table Target

\tcolumn Channel
\t\tdataType: string
\t\tsourceColumn: channel
\tcolumn Goal
\t\tdataType: double
\t\tsourceColumn: goal

relationship r1
\tfromColumn: Sales.ProductKey
\ttoColumn: Product.ProductKey

relationship r2
\tfromColumn: Sales.SaleDate
\ttoColumn: Date.Date

relationship r3
\tisActive: false
\tfromColumn: Sales.ShipDate
\ttoColumn: Date.Date

role 'Red Only'
\tmodelPermission: read

\ttablePermission Product = Product[Color] = "Red"

role 'Bikes Only'
\tmodelPermission: read

\ttablePermission Product = Product[Category] = "Bikes"

role 'Online 2024'
\tmodelPermission: read

\ttablePermission Sales = Sales[Channel] = "Online"
\ttablePermission Date = 'Date'[Year] = 2024

role 'By User'
\tmodelPermission: read

\ttablePermission Product = Product[Name] = USERNAME()

role 'No Price'
\tmodelPermission: read

\ttablePermission Sales

\t\tcolumnPermission Price
\t\t\tmetadataPermission: none

\ttablePermission Target
\t\tmetadataPermission: none
"""

SALES_CSV = """sale_date,product_key,qty,price,channel,ship_date
2023-01-15,1,2,100,Online,2023-01-20
2023-02-10,2,1,300,Store,2023-03-01
2023-02-20,3,5,10,Online,2023-02-25
2023-07-01,1,1,100,Store,2023-07-05
2024-01-20,1,3,100,Online,2024-01-25
2024-02-10,3,10,10,Store,2024-02-15
2024-02-29,2,2,300,Online,2024-03-02
2024-08-05,99,1,50,Online,2024-08-06
"""

PRODUCT_CSV = """product_key,name,category,color
1,A,Bikes,Red
2,B,Bikes,Blue
3,C,Parts,Red
4,D,Parts,Blue
"""


@pytest.fixture(scope="session")
def tiny(tmp_path_factory) -> Project:
    root = tmp_path_factory.mktemp("tiny")
    (root / "definition").mkdir()
    (root / "definition" / "model.tmdl").write_text(TINY_TMDL)
    (root / "sales.csv").write_text(SALES_CSV)
    (root / "product.csv").write_text(PRODUCT_CSV)
    (root / "target.csv").write_text("channel,goal\nOnline,1000\nPhone,200\nStore,400\n")
    import datetime as dt

    lines = ["d,y,m"]
    day = dt.date(2023, 1, 1)
    while day <= dt.date(2024, 12, 31):
        lines.append(f"{day.isoformat()},{day.year},{day.month}")
        day += dt.timedelta(days=1)
    (root / "date.csv").write_text("\n".join(lines) + "\n")
    (root / "opentabular.yml").write_text(
        "model: definition\n"
        "sources:\n  Sales: sales.csv\n  Product: product.csv\n  Date: date.csv\n  Target: target.csv\n"
    )
    return Project.load(root)


@pytest.fixture(scope="session")
def sales() -> Project:
    return Project.load(ROOT / "examples" / "sales")
