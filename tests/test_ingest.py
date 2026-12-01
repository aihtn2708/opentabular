"""Bring your own data: import files into a project and edit its measures."""
import datetime as dt
import shutil
from pathlib import Path

import pytest

from opentabular import Project, Query
from opentabular.model.edit import EditError, add_sources, delete_measure, upsert_measure
from opentabular.selfservice.ingest import ImportError_, friendly, import_files

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "examples" / "sales" / "data"


@pytest.fixture()
def shop(tmp_path):
    result = import_files(tmp_path / "shop", [DATA / "sales.csv", DATA / "product.csv", DATA / "customer.csv"])
    return tmp_path / "shop", result


def test_names_are_made_friendly():
    assert friendly("order_date") == "Order Date"
    assert friendly("CustomerID") == "Customer ID"
    assert friendly("unit-price") == "Unit Price"
    assert friendly("SKU code") == "SKU Code"


def test_import_builds_a_model_with_keys_measures_relationships_and_a_calendar(shop):
    root, result = shop
    tables = {t["name"]: t for t in result.tables}
    assert set(tables) == {"Sales", "Product", "Customer"}
    assert tables["Product"]["key"] == "Product Key" and tables["Sales"]["key"] is None
    assert result.relationships == [
        "'Sales'[Customer Key] -> 'Customer'[Customer Key]",
        "'Sales'[Product Key] -> 'Product'[Product Key]",
        "'Sales'[Order Date] -> 'Date'[Date]",
    ]
    assert result.calendar == "Date"
    # Identifiers and rates are not summed; quantities are.
    assert "Total Quantity" in result.measures and "Average Unit Price" in result.measures
    assert not any(m in result.measures for m in ("Total Order ID", "Total Product Key", "Total Unit Price"))
    project = Project.load(root)
    assert [i for i in project.validate(check_sources=True) if i.level in ("error", "info")] == []


def test_imported_model_gives_the_same_numbers_as_the_hand_written_one(shop, sales):
    root, _ = shop
    mine = Project.load(root)
    got = mine.run(Query(["Total Quantity", "Sales Rows"], ["Product[Category]", "'Date'[Year]"])).rows
    want = sales.run(Query(["Total Quantity", "N = COUNTROWS(Sales)"], ["Product[Category]", "'Date'[Year]"]),
                     True).rows
    assert got == want
    # Time intelligence works on the generated calendar.
    ly = mine.run(Query(["LY = CALCULATE([Total Quantity], SAMEPERIODLASTYEAR('Date'[Date]))"],
                        ["'Date'[Year]"]), True).rows
    assert ly == [(2024, 1358)]


def test_a_second_import_relates_to_existing_tables_and_extends_the_calendar(shop, tmp_path):
    root, _ = shop
    (tmp_path / "targets.csv").write_text("product_key,target_date,target\n1,2025-03-01,10\n2,2025-03-01,5\n")
    result = import_files(root, [tmp_path / "targets.csv"])
    assert result.relationships == ["'Targets'[Product Key] -> 'Product'[Product Key]",
                                    "'Targets'[Target Date] -> 'Date'[Date]"]
    project = Project.load(root)
    assert project.run(Query(["Total Target"], ["'Date'[Year]"])).rows == [(2025, 15)]
    calendar = (root / "data" / "date.csv").read_text().splitlines()
    assert calendar[1].startswith("2023-01-01") and calendar[-1].startswith("2025-12-31")


def test_excel_sheets_become_tables(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    orders = book.active
    orders.title = "Orders"
    orders.append(["Order ID", "Region Code", "Ordered", "Amount"])
    orders.append([1, "N", dt.date(2024, 1, 5), 120.5])
    orders.append([2, "S", dt.date(2024, 2, 9), 80])
    orders.append([3, "N", dt.date(2024, 2, 20), 40])
    regions = book.create_sheet("Regions")
    regions.append(["Region Code", "Region"])
    regions.append(["N", "North"])
    regions.append(["S", "South"])
    book.create_sheet("Empty")
    book.save(tmp_path / "book.xlsx")
    result = import_files(tmp_path / "p", [tmp_path / "book.xlsx"])
    assert [t["name"] for t in result.tables] == ["Orders", "Regions"]
    assert "'Orders'[Region Code] -> 'Regions'[Region Code]" in result.relationships
    project = Project.load(tmp_path / "p")
    assert project.run(Query(["Total Amount"], ["Regions[Region]"])).rows == [("North", 160.5), ("South", 80)]


def test_unsupported_and_unreadable_files_are_refused(tmp_path):
    (tmp_path / "notes.txt").write_text("hello")
    with pytest.raises(ImportError_, match="unsupported file type"):
        import_files(tmp_path / "p", [tmp_path / "notes.txt"])
    with pytest.raises(ImportError_, match="file not found"):
        import_files(tmp_path / "p", [tmp_path / "missing.csv"])


def test_measures_are_added_replaced_and_deleted_in_place(tmp_path):
    root = tmp_path / "sales"
    shutil.copytree(ROOT / "examples" / "sales", root)
    definition = root / "definition"
    before = (definition / "tables" / "Sales.tmdl").read_text()
    upsert_measure(definition, "Sales", "Big Orders", "CALCULATE([Orders], Sales[Quantity] >= 5)",
                   "Orders with a line of five units or more.", "#,##0", "Volume")
    p = Project.load(root)
    assert p.model.find_measure("Big Orders").description == "Orders with a line of five units or more."
    value = p.run(Query(["Big Orders"])).rows[0][0]
    assert value > 0
    # Replacing keeps the position; a multi-line expression is indented as TMDL expects.
    upsert_measure(definition, "Sales", "Big Orders",
                   "VAR n = 5\nRETURN\n    CALCULATE([Orders], Sales[Quantity] >= n)", None, "#,##0")
    p = Project.load(root)
    assert p.run(Query(["Big Orders"])).rows[0][0] == value
    assert p.model.find_measure("Big Orders").expression.splitlines()[2] == "    CALCULATE([Orders], Sales[Quantity] >= n)"
    delete_measure(definition, "Big Orders")
    assert (definition / "tables" / "Sales.tmdl").read_text() == before
    with pytest.raises(EditError, match="no measure named"):
        delete_measure(definition, "Big Orders")
    with pytest.raises(EditError, match="no TMDL file declares table"):
        upsert_measure(definition, "Nope", "X", "1")


def test_sources_are_added_without_losing_comments(tmp_path):
    cfg = tmp_path / "opentabular.yml"
    cfg.write_text("# keep me\nmodel: definition\nsources:\n  A: data/a.csv  # first\n\nsecurity:\n  users: []\n")
    add_sources(cfg, {"B": "data/b.csv", "Odd: Name": "data/c.csv"})
    text = cfg.read_text()
    assert text.startswith("# keep me") and "# first" in text
    import yaml

    assert yaml.safe_load(text)["sources"] == {"A": "data/a.csv", "B": "data/b.csv", "Odd: Name": "data/c.csv"}
