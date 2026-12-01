"""Compiler semantics, checked against values worked out by hand.

The `tiny` data set (see conftest.py):

    date        product  qty  price  channel   amount
    2023-01-15  A (1)      2    100  Online       200
    2023-02-10  B (2)      1    300  Store        300
    2023-02-20  C (3)      5     10  Online        50
    2023-07-01  A (1)      1    100  Store        100
    2024-01-20  A (1)      3    100  Online       300
    2024-02-10  C (3)     10     10  Store        100
    2024-02-29  B (2)      2    300  Online       600
    2024-08-05  ? (99)     1     50  Online        50   <- product key with no product

    Products: A Bikes/Red, B Bikes/Blue, C Parts/Red, D Parts/Blue (never sold)
    Totals: 2023 = 650, 2024 = 1050, all = 1700
"""
import pytest

from opentabular import CompileError, Query, UnsupportedError


def run(project, measures, group_by=(), filters=(), **kw):
    q = Query(list(measures), list(group_by), list(filters), **kw)
    return project.run(q, allow_adhoc_measures=True).rows


def one(project, measure, filters=()):
    ((value,),) = run(project, [measure], filters=filters)
    return value


# -- aggregation ------------------------------------------------------------

def test_grand_totals(tiny):
    assert one(tiny, "Total") == 1700
    assert one(tiny, "Qty") == 25
    assert one(tiny, "Avg Qty") == pytest.approx(25 / 8)
    assert one(tiny, "Products Sold") == 4          # keys 1, 2, 3, 99
    assert one(tiny, "Big Lines") == 2              # qty 5 and qty 10
    assert one(tiny, "Product Count") == 4


def test_group_by_dimension_includes_blank_member(tiny):
    # The sale with no matching product lands on a blank category, as in DAX.
    assert run(tiny, ["Total"], ["Product[Category]"]) == [("Bikes", 1500), ("Parts", 150), (None, 50)]


def test_group_by_two_tables(tiny):
    rows = run(tiny, ["Total"], ["'Date'[Year]", "Product[Category]"])
    assert rows == [
        (2023, "Bikes", 600), (2023, "Parts", 50),
        (2024, "Bikes", 900), (2024, "Parts", 100), (2024, None, 50),
    ]


def test_query_filters(tiny):
    assert one(tiny, "Total", ['Product[Category] = "Bikes"']) == 1500
    assert one(tiny, "Total", ['Product[Color] IN {"Red"}', "'Date'[Year] = 2024"]) == 400
    assert one(tiny, "Total", [{"column": "Sales[Channel]", "op": "!=", "value": "Online"}]) == 500
    assert one(tiny, "Total", [{"column": "'Date'[Year]", "op": "in", "value": [2023]}]) == 650
    assert one(tiny, "Total", ['NOT Product[Color] IN {"Red"}']) == 900
    assert one(tiny, "Total", ["'Date'[Date] >= DATE(2024, 2, 1)"]) == 750


def test_measure_on_unrelated_table_repeats(tiny):
    # Sales does not filter Product, so the product count is 4 on every row.
    assert run(tiny, ["Product Count"], ["Sales[Channel]"]) == [("Online", 4), ("Store", 4)]


def test_ad_hoc_measure(tiny):
    assert one(tiny, "Max Price = MAX(Sales[Price])") == 300
    assert one(tiny, "Net = [Total] * 0.9") == pytest.approx(1530)
    assert one(tiny, 'Label = IF([Total] > 1000, "high", "low")') == "high"
    assert one(tiny, 'Tier = SWITCH(TRUE(), [Total] > 5000, "A", [Total] > 1000, "B", "C")') == "B"
    assert one(tiny, "Related = SUMX(Sales, IF(RELATED(Product[Color]) = \"Red\", Sales[Qty], 0))") == 21


# -- CALCULATE --------------------------------------------------------------

def test_calculate_adds_a_filter(tiny):
    assert one(tiny, "Online") == 1200
    assert run(tiny, ["Online"], ["'Date'[Year]"]) == [(2023, 250), (2024, 950)]


def test_calculate_filter_replaces_filter_on_same_column(tiny):
    # Grouped by colour, the Color = "Red" filter overrides the row's colour.
    assert run(tiny, ["Red"], ["Product[Color]"]) == [("Blue", 750), ("Red", 750)]
    # KEEPFILTERS intersects instead, so only the Red row survives.
    assert run(tiny, ["Red Kept"], ["Product[Color]"]) == [("Red", 750)]
    # A filter on another column of the same table is kept.
    assert run(tiny, ["Red"], ["Product[Category]"]) == [("Bikes", 600), ("Parts", 150)]


def test_all_removes_filters_for_share_of_total(tiny):
    rows = run(tiny, ["Total", "Share of Products"], ["Product[Category]"])
    assert rows[0] == ("Bikes", 1500, pytest.approx(1500 / 1700))
    assert rows[1] == ("Parts", 150, pytest.approx(150 / 1700))
    assert rows[2] == (None, 50, pytest.approx(50 / 1700))     # blank member is kept
    # ALL(Product) also removes a query filter on Product.
    assert one(tiny, "Share of Products", ['Product[Category] = "Bikes"']) == pytest.approx(1500 / 1700)
    # ... but not a filter on another table.
    assert one(tiny, "Share of Products", ["'Date'[Year] = 2023"]) == pytest.approx(1.0)


def test_blank_is_zero_in_subtraction(tiny):
    rows = dict(((y, m), v) for y, m, v in run(tiny, ["Not Online"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert rows[(2023, 2)] == 300      # 350 total - 50 online
    assert rows[(2023, 7)] == 100      # 100 total - BLANK online
    assert rows[(2023, 1)] == 0        # 200 total - 200 online


def test_variable_is_evaluated_where_it_is_defined(tiny):
    assert one(tiny, "Red Var") == 750
    # Total is captured outside CALCULATE, so the inner filter does not touch it.
    dax = 'V = VAR t = [Total] RETURN CALCULATE(t, Sales[Channel] = "Online")'
    assert one(tiny, dax) == 1700


# -- time intelligence ------------------------------------------------------

def test_same_period_last_year(tiny):
    rows = run(tiny, ["Total", "LY", "YoY %"], ["'Date'[Year]"])
    assert rows == [(2023, 650, None, None), (2024, 1050, 650, pytest.approx(400 / 650))]
    by_month = dict(((y, m), v) for y, m, v in run(tiny, ["LY"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert by_month == {(2024, 1): 200, (2024, 2): 350, (2024, 7): 100}
    assert one(tiny, "LY", ["'Date'[Year] = 2024"]) == 650


def test_dateadd_previous_month(tiny):
    by_month = dict(((y, m), v) for y, m, v in run(tiny, ["Prev Month"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert by_month[(2023, 2)] == 200
    assert by_month[(2024, 3)] == 700
    assert (2023, 1) not in by_month


def test_year_to_date(tiny):
    by_month = dict(((y, m), v) for y, m, v in run(tiny, ["YTD"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert [by_month[(2023, m)] for m in (1, 2, 3, 6, 7, 12)] == [200, 550, 550, 550, 650, 650]
    assert [by_month[(2024, m)] for m in (1, 2, 7, 8, 12)] == [300, 1000, 1000, 1050, 1050]
    assert one(tiny, "YTD") == 1050                 # last date in the calendar is in 2024
    assert one(tiny, "YTD", ["'Date'[Year] = 2023"]) == 650


def test_year_to_date_last_year(tiny):
    by_month = dict(((y, m), v) for y, m, v in run(tiny, ["YTD LY"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert by_month[(2024, 1)] == 200
    assert by_month[(2024, 2)] == 550               # anchor 2024-02-29 shifts to 2023-02-28
    assert by_month[(2024, 12)] == 650
    assert (2023, 6) not in by_month


def test_rolling_window_and_running_total(tiny):
    rolling = dict(((y, m), v) for y, m, v in run(tiny, ["Rolling 3M"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert rolling[(2023, 3)] == 550                # Jan + Feb 2023
    assert rolling[(2024, 2)] == 1000               # 2023-11-30 .. 2024-02-29
    assert rolling[(2024, 4)] == 700                # Feb 2024 only
    assert run(tiny, ["Cumulative"], ["'Date'[Year]"]) == [(2023, 650), (2024, 1700)]
    assert one(tiny, "Cumulative") == 1700


def test_time_intelligence_keeps_other_dimensions(tiny):
    rows = run(tiny, ["LY"], ["Product[Category]"], ["'Date'[Year] = 2024"])
    assert rows == [("Bikes", 600), ("Parts", 50)]
    assert run(tiny, ["All Dates"], ["'Date'[Year]"]) == [(2023, 1700), (2024, 1700)]


# -- level of detail: iterating the values of a column ----------------------

def test_iterating_column_values_evaluates_the_measure_per_value(tiny):
    # Bikes 1500 + Parts 150 + blank 50
    assert one(tiny, "Transition") == 1700
    assert run(tiny, ["Transition"], ["'Date'[Year]"]) == [(2023, 650), (2024, 1050)]
    # Monthly totals 2023: 200, 350, 100. 2024: 300, 700, 50.
    rows = run(tiny, ["M = AVERAGEX(VALUES('Date'[MonthNo]), [Total])"], ["'Date'[Year]"])
    assert rows == [(2023, pytest.approx(650 / 3)), (2024, pytest.approx(350))]
    # Across both years the month numbers are Jan 500, Feb 1050, Jul 100, Aug 50.
    assert one(tiny, "M = AVERAGEX(VALUES('Date'[MonthNo]), [Total])") == pytest.approx(425)
    assert one(tiny, "M = AVERAGEX(VALUES('Date'[MonthNo]), [Total])", ["'Date'[Year] = 2024"]) == pytest.approx(350)


def test_filter_over_column_values_and_row_value_access(tiny):
    # Products by revenue: A 600, B 900, C 150, D none, blank 50.
    assert one(tiny, "N = COUNTROWS(FILTER(VALUES(Product[Name]), [Total] > 500))") == 2
    assert one(tiny, "S = SUMX(FILTER(VALUES(Product[Name]), [Total] > 500), [Total])") == 1500
    rows = run(tiny, ["Best = MAXX(VALUES(Product[Name]), [Total])"], ["Product[Category]"])
    assert rows == [("Bikes", 900), ("Parts", 150), (None, 50)]
    # The iterated column is readable in the row expression.
    assert one(tiny, 'R = SUMX(VALUES(Product[Color]), IF(Product[Color] = "Red", [Total]))') == 750


def test_context_transition_needs_a_measure_or_calculate(tiny):
    # A bare aggregation inside the iterator is not filtered by the row: 25 for every category.
    assert one(tiny, "X = AVERAGEX(VALUES(Product[Category]), SUM(Sales[Qty]))") == 25
    # CALCULATE performs the transition: Bikes 9, Parts 15, blank 1.
    assert one(tiny, "X = MAXX(VALUES(Product[Category]), CALCULATE(SUM(Sales[Qty])))") == 15
    # CALCULATE filters apply after the transition, so ALL(Product) wins.
    assert one(tiny, "X = AVERAGEX(VALUES(Product[Category]), CALCULATE([Total], ALL(Product)))") == 1700
    assert one(tiny, 'X = AVERAGEX(VALUES(\'Date\'[Year]), CALCULATE([Total], Sales[Channel] = "Online"))') == 600


def test_summarize_and_all_as_iterator_sources(tiny):
    # Existing (category, year) pairs: Bikes and Parts in both years, blank in 2024.
    assert one(tiny, "N = COUNTROWS(SUMMARIZE(Sales, Product[Category], 'Date'[Year]))") == 5
    assert one(tiny, "X = MAXX(SUMMARIZE(Sales, 'Date'[Year], 'Date'[MonthNo]), [Total])") == 700
    # ALL(column) ignores the grouping on that column: the best category on every row.
    rows = run(tiny, ["Top = MAXX(ALL(Product[Category]), [Total])"], ["Product[Category]"])
    assert rows == [("Bikes", 1500), ("Parts", 1500)]


def test_level_of_detail_combines_with_time_intelligence(tiny):
    # Last year's revenue per category in 2024: Bikes 600, Parts 50.
    rows = run(tiny, ["X = AVERAGEX(VALUES(Product[Category]), [LY])"], ["'Date'[Year]"])
    assert rows == [(2024, pytest.approx(325))]


# -- row-by-row iteration with measures -------------------------------------

def test_iterating_a_dimension_table_with_a_measure(tiny):
    # Product totals: A 600, B 900, C 150, D none.
    assert one(tiny, "X = MAXX(Product, [Total])") == 900
    assert one(tiny, "N = COUNTROWS(FILTER(Product, [Total] > 500))") == 2
    # A row filter on the table plus a measure per row: the red products A and C.
    assert one(tiny, 'X = SUMX(FILTER(Product, Product[Color] = "Red"), [Total])') == 750
    # Row columns, bare [Column] references and arithmetic with the measure.
    assert one(tiny, 'X = SUMX(Product, IF([Color] = "Blue", [Total] * 2, 0))') == 1800
    rows = run(tiny, ["X = SUMX(Product, [Total] * 0.1)"], ["Product[Category]"])
    assert rows[:2] == [("Bikes", pytest.approx(150)), ("Parts", pytest.approx(15))]
    # ALL(table) ignores the outer product filter.
    assert one(tiny, "X = MAXX(ALL(Product), [Total])", ['Product[Category] = "Parts"']) == 900


# -- ranking and top N ------------------------------------------------------

def test_rankx_over_column_values(tiny):
    rows = run(tiny, ["Total", "Rank"], ["Product[Name]"])
    # D has no sales, so it has no row. The sale with no product ranks last.
    assert rows == [("A", 600, 2), ("B", 900, 1), ("C", 150, 3), (None, 50, 4)]
    asc = run(tiny, ["R = RANKX(ALL(Product[Name]), [Total], , ASC)"], ["Product[Name]"])
    assert asc == [("A", 3), ("B", 4), ("C", 2), (None, 1)]
    # ALL(Product[Name]) keeps the category filter, so the rank restarts per category.
    rows = run(tiny, ["Rank"], ["Product[Category]", "Product[Name]"])
    assert rows == [("Bikes", "A", 2), ("Bikes", "B", 1), ("Parts", "C", 1), (None, None, 1)]


def test_rankx_over_a_table_and_with_ties(tiny):
    rows = run(tiny, ["R = RANKX(ALL(Product), [Total])"], ["Product[Name]"])
    assert rows[:3] == [("A", 2), ("B", 1), ("C", 3)]
    # Quantities by product: A 6, B 3, C 15, blank 1. By colour: Red 21, Blue 3.
    # Rank colours by distinct sale years (both 2): a tie.
    dax = "R = RANKX(ALL(Product[Color]), CALCULATE(DISTINCTCOUNT('Date'[Year])), , DESC, DENSE)"
    assert run(tiny, [dax], ["Product[Color]"]) == [("Blue", 1), ("Red", 1)]


def test_topn_as_an_iterator_source(tiny):
    assert one(tiny, "X = SUMX(TOPN(2, VALUES(Product[Name]), [Total]), [Total])") == 1500
    rows = run(tiny, ["X = SUMX(TOPN(1, VALUES(Product[Name]), [Total]), [Total])"], ["Product[Category]"])
    assert rows == [("Bikes", 900), ("Parts", 150), (None, 50)]
    # Order by one measure, sum another: the top product by quantity is C (15 units).
    assert one(tiny, "X = SUMX(TOPN(1, VALUES(Product[Name]), [Qty]), [Total])") == 150
    assert one(tiny, "X = SUMX(TOPN(2, Product, [Total]), [Total])") == 1500


# -- single values ----------------------------------------------------------

def test_selectedvalue_hasonevalue_and_isinscope(tiny):
    rows = run(tiny, ["C = SELECTEDVALUE(Product[Category])"], ["Product[Name]"])
    assert rows == [("A", "Bikes"), ("B", "Bikes"), ("C", "Parts"), ("D", "Parts")]
    assert one(tiny, 'C = SELECTEDVALUE(Product[Color], "several")') == "several"
    assert one(tiny, "H = HASONEVALUE(Product[Category])") is False
    assert one(tiny, "H = HASONEVALUE(Product[Category])", ['Product[Category] = "Bikes"']) is True
    # The usual guard: show the total only at the category level.
    dax = "G = IF(ISINSCOPE(Product[Category]), [Total])"
    assert run(tiny, [dax], ["Product[Category]"])[:2] == [("Bikes", 1500), ("Parts", 150)]
    assert run(tiny, [dax]) == []
    assert one(tiny, "F = ISFILTERED(Product[Color])", ['Product[Color] = "Red"']) is True
    assert one(tiny, "F = ISFILTERED(Product[Color])") is False


# -- inactive relationships -------------------------------------------------

def test_userelationship_switches_the_date_used(tiny):
    # Shipped amounts by month: 2023 Jan 200, Feb 50, Mar 300, Jul 100; 2024 Jan 300, Feb 100, Mar 600, Aug 50.
    assert one(tiny, "Shipped") == 1700
    by_month = dict(((y, m), v) for y, m, v in run(tiny, ["Shipped"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert by_month == {(2023, 1): 200, (2023, 2): 50, (2023, 3): 300, (2023, 7): 100,
                        (2024, 1): 300, (2024, 2): 100, (2024, 3): 600, (2024, 8): 50}
    # Ordered and shipped side by side use different joins in one query.
    rows = run(tiny, ["Total", "Shipped"], ["'Date'[Year]", "'Date'[MonthNo]"], ["'Date'[Year] = 2024"])
    assert rows == [(2024, 1, 300, 300), (2024, 2, 700, 100), (2024, 3, None, 600), (2024, 8, 50, 50)]
    # Time intelligence follows the activated relationship: shipped in 2023 is 650.
    dax = "X = CALCULATE([Shipped], SAMEPERIODLASTYEAR('Date'[Date]))"
    assert run(tiny, [dax], ["'Date'[Year]"]) == [(2024, 650)]
    with pytest.raises(CompileError, match="no relationship"):
        tiny.compile(Query(["X = CALCULATE([Total], USERELATIONSHIP(Sales[Qty], 'Date'[Date]))"]), True)


# -- calculated columns -----------------------------------------------------

def test_calculated_columns_in_aggregations_grouping_and_filters(tiny):
    assert one(tiny, "Amount Sum") == 1700
    assert run(tiny, ["Amount Sum"], ["Sales[Category]"]) == [("Bikes", 1500), ("Parts", 150), (None, 50)]
    # Product[Tone] is "Warm" for red products. The sale with no product has no tone.
    assert run(tiny, ["Total"], ["Product[Tone]"]) == [("Cool", 900), ("Warm", 750), (None, 50)]
    assert one(tiny, "Total", ['Product[Tone] = "Warm"']) == 750
    # A CALCULATE filter on a calculated column replaces a grouping on that column.
    rows = run(tiny, ['X = CALCULATE([Total], Product[Tone] = "Warm")'], ["Product[Tone]"])
    assert rows == [("Cool", 750), ("Warm", 750)]
    assert one(tiny, "X = SUMX(Sales, Sales[Amount] * 2)") == 3400


# -- whole previous, next and parallel periods ------------------------------

def test_previous_next_and_parallel_periods(tiny):
    prev = dict(((y, m), v) for y, m, v in run(
        tiny, ["P = CALCULATE([Total], PREVIOUSMONTH('Date'[Date]))"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert prev == {(2023, 2): 200, (2023, 3): 350, (2023, 8): 100, (2024, 2): 300, (2024, 3): 700, (2024, 9): 50}
    nxt = dict(((y, m), v) for y, m, v in run(
        tiny, ["N = CALCULATE([Total], NEXTMONTH('Date'[Date]))"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert nxt[(2023, 1)] == 350 and nxt[(2023, 12)] == 300
    assert run(tiny, ["P = CALCULATE([Total], PREVIOUSYEAR('Date'[Date]))"], ["'Date'[Year]"]) == [(2024, 650)]
    # A whole year back from February 2024 is all of 2023, unlike SAMEPERIODLASTYEAR (350).
    par = dict(((y, m), v) for y, m, v in run(
        tiny, ["P = CALCULATE([Total], PARALLELPERIOD('Date'[Date], -1, YEAR))"], ["'Date'[Year]", "'Date'[MonthNo]"]))
    assert par[(2024, 2)] == 650 and par[(2024, 11)] == 650 and (2023, 2) not in par


def test_datesbetween_replaces_the_date_filter(tiny):
    dax = "X = CALCULATE([Total], DATESBETWEEN('Date'[Date], DATE(2023, 2, 1), DATE(2023, 7, 31)))"
    assert one(tiny, dax) == 450
    assert run(tiny, [dax], ["'Date'[Year]"]) == [(2023, 450), (2024, 450)]
    assert one(tiny, "X = CALCULATE([Total], DATESBETWEEN('Date'[Date], DATE(2024, 2, 1), BLANK()))") == 750


# -- filters computed from measures -----------------------------------------
# Revenue by product and year: 2023 A 300, B 300, C 50; 2024 A 300, B 600, C 100, no product 50.

def test_filter_over_values_with_a_measure_condition(tiny):
    dax = "X = CALCULATE([Total], FILTER(VALUES(Product[Name]), [Total] > 500))"
    assert one(tiny, dax) == 1500                                       # A 600 + B 900
    assert run(tiny, [dax], ["'Date'[Year]"]) == [(2024, 600)]          # only B passes, in 2024
    assert run(tiny, [dax], ["Product[Category]"]) == [("Bikes", 1500)]
    assert run(tiny, [dax], ["Product[Name]"]) == [("A", 600), ("B", 900)]


def test_filter_over_all_values_replaces_the_grouping(tiny):
    bikes_parts = ['Product[Category] IN {"Bikes", "Parts"}']
    dax = "X = CALCULATE([Total], FILTER(ALL(Product[Name]), [Total] > 500))"
    assert run(tiny, [dax], ["Product[Name]"], bikes_parts) == [
        ("A", 1500), ("B", 1500), ("C", 1500), ("D", 1500)]
    kept = "X = CALCULATE([Total], KEEPFILTERS(FILTER(ALL(Product[Name]), [Total] > 500)))"
    assert run(tiny, [kept], ["Product[Name]"]) == [("A", 600), ("B", 900)]


def test_topn_as_a_filter(tiny):
    dax = "X = CALCULATE([Total], TOPN(2, VALUES(Product[Name]), [Total]))"
    assert one(tiny, dax) == 1500
    # 2023: A and B tie at 300, so both are kept.
    assert run(tiny, [dax], ["'Date'[Year]"]) == [(2023, 600), (2024, 900)]
    best = "X = CALCULATE([Total], TOPN(1, ALL(Product[Name]), [Total]))"
    rows = run(tiny, [best], ["Product[Name]"], ['Product[Category] IN {"Bikes", "Parts"}'])
    assert rows == [("A", 900), ("B", 900), ("C", 900), ("D", 900)]


def test_filter_over_table_rows_with_a_measure(tiny):
    dax = "X = CALCULATE([Total], FILTER(Product, [Total] > 500))"
    assert one(tiny, dax) == 1500
    assert run(tiny, [dax], ["Product[Color]"]) == [("Blue", 900), ("Red", 600)]
    # Sales has no key: a row is identified by all of its columns.
    assert one(tiny, "X = CALCULATE([Qty], FILTER(Sales, [Total] >= 300))") == 6


def test_treatas_links_an_unrelated_table(tiny):
    dax = "X = CALCULATE([Total], TREATAS(VALUES(Target[Channel]), Sales[Channel]))"
    rows = run(tiny, ["Goal", dax], ["Target[Channel]"])
    assert rows == [("Online", 1000, 1200), ("Phone", 200, None), ("Store", 400, 500)]
    assert one(tiny, dax) == 1700
    # Without TREATAS the goal table does not filter sales at all.
    assert run(tiny, ["Total"], ["Target[Channel]"]) == [("Online", 1700), ("Phone", 1700), ("Store", 1700)]
    assert one(tiny, 'X = CALCULATE([Total], TREATAS({"Store"}, Sales[Channel]))') == 500


def test_measure_filters_combine_with_time_intelligence_and_iterators(tiny):
    dax = "X = CALCULATE([LY], FILTER(VALUES(Product[Name]), [Total] > 500))"
    assert run(tiny, [dax], ["'Date'[Year]"]) == [(2024, 300)]          # B, measured in 2023
    per_year = "X = SUMX(VALUES('Date'[Year]), CALCULATE([Total], FILTER(VALUES(Product[Name]), [Total] > 250)))"
    assert one(tiny, per_year) == 1500                                  # 2023 A+B 600, 2024 A+B 900


# -- variables that hold aggregated values ----------------------------------

def test_aggregated_variables_inside_iterators_and_filters(tiny):
    share = "X = VAR t = [Total] RETURN MAXX(VALUES(Product[Category]), DIVIDE([Total], t))"
    assert one(tiny, share) == pytest.approx(1500 / 1700)
    assert run(tiny, [share], ["'Date'[Year]"]) == [
        (2023, pytest.approx(600 / 650)), (2024, pytest.approx(900 / 1050))]
    above = "X = VAR t = [Total] / 4 RETURN CALCULATE([Total], FILTER(VALUES(Product[Name]), [Total] > t))"
    assert one(tiny, above) == 1500                                     # t = 425
    assert run(tiny, [above], ["'Date'[Year]"]) == [(2023, 600), (2024, 900)]
    big = "X = VAR avg = [Avg Qty] RETURN COUNTROWS(FILTER(Sales, Sales[Qty] > avg))"
    assert one(tiny, big) == 2                                          # average 3.125: lines of 5 and 10
    assert run(tiny, [big], ["'Date'[Year]"]) == [(2023, 1), (2024, 1)]


# -- rows of a table without a key ------------------------------------------

def test_iterating_a_fact_table_with_a_measure(tiny):
    assert one(tiny, "X = SUMX(Sales, [Total])") == 1700
    assert one(tiny, "X = MAXX(Sales, [Total])") == 600
    assert one(tiny, "X = AVERAGEX(Sales, [Qty])") == pytest.approx(25 / 8)
    assert run(tiny, ["X = MAXX(Sales, [Total])"], ["'Date'[Year]"]) == [(2023, 300), (2024, 600)]


def test_identical_rows_are_counted_as_dax_counts_them(tmp_path):
    from opentabular import Project

    (tmp_path / "definition").mkdir()
    (tmp_path / "definition" / "m.tmdl").write_text(
        "table T\n\tmeasure Amount = SUM(T[x])\n"
        "\tcolumn k\n\t\tdataType: string\n\t\tsourceColumn: k\n"
        "\tcolumn x\n\t\tdataType: int64\n\t\tsourceColumn: x\n"
    )
    (tmp_path / "t.csv").write_text("k,x\na,1\na,1\nb,5\n")       # two identical rows
    (tmp_path / "opentabular.yml").write_text("sources:\n  T: t.csv\n")
    p = Project.load(tmp_path)
    # Context transition on an "a" row filters both identical rows: 2 per row, twice.
    assert p.run(Query(["X = SUMX(T, [Amount])"]), True).rows == [(9,)]
    assert p.run(Query(["X = AVERAGEX(T, [Amount])"]), True).rows == [(pytest.approx(3),)]
    assert p.run(Query(["X = COUNTX(T, [Amount])"]), True).rows == [(3,)]
    assert p.run(Query(["X = MINX(T, [Amount])"]), True).rows == [(2,)]


# -- ALLSELECTED: the query's own filters are the selection -----------------

def test_allselected_restores_the_query_filters(tiny):
    red = ['Product[Color] = "Red"']
    rows = run(tiny, ["Total", "X = CALCULATE([Total], ALLSELECTED(Product))",
                      "All = CALCULATE([Total], ALL(Product))"], ["Product[Name]"], red)
    assert rows == [("A", 600, 750, 1700), ("C", 150, 750, 1700)]
    share = "S = DIVIDE([Total], CALCULATE([Total], ALLSELECTED(Product[Name])))"
    assert run(tiny, [share], ["Product[Name]"], red) == [("A", pytest.approx(0.8)), ("C", pytest.approx(0.2))]
    everything = "X = CALCULATE([Total], ALLSELECTED())"
    assert run(tiny, [everything], ["'Date'[Year]", "Product[Name]"], red)[:2] == [(2023, "A", 750), (2023, "C", 750)]
    best = "X = MAXX(ALLSELECTED(Product[Name]), [Total])"
    assert run(tiny, [best], ["Product[Name]"], red) == [("A", 600), ("C", 600)]


# -- table functions as iterator sources ------------------------------------

def test_addcolumns_summarize_and_crossjoin_as_iterator_sources(tiny):
    assert one(tiny, 'X = SUMX(ADDCOLUMNS(VALUES(Product[Category]), "@t", [Total]), [@t] * 2)') == 3400
    assert one(tiny, 'X = MAXX(FILTER(ADDCOLUMNS(VALUES(Product[Name]), "@t", [Total]), [@t] < 800), [@t])') == 600
    assert one(tiny, "X = AVERAGEX(SUMMARIZE(Sales, 'Date'[Year], \"@t\", [Total]), [@t])") == 850
    # Revenue by colour and year: Red 2023 350, Red 2024 400, Blue 2023 300, Blue 2024 600.
    assert one(tiny, "X = MAXX(CROSSJOIN(VALUES(Product[Color]), VALUES('Date'[Year])), [Total])") == 600
    bikes = ['Product[Category] = "Bikes"']
    assert one(tiny, "X = COUNTROWS(CROSSJOIN(VALUES(Product[Color]), VALUES('Date'[Year])))", bikes) == 4
    rank = 'R = RANKX(ADDCOLUMNS(ALL(Product[Name]), "@q", [Qty]), [@q], [Qty])'
    assert run(tiny, [rank], ["Product[Name]"])[:3] == [("A", 2), ("B", 3), ("C", 1)]


# -- CONCATENATEX -----------------------------------------------------------

def test_concatenatex(tiny):
    assert one(tiny, 'X = CONCATENATEX(VALUES(Product[Name]), Product[Name], ", ")') == "A, B, C, D"
    assert one(tiny, 'X = CONCATENATEX(VALUES(Product[Name]), Product[Name], "|", [Total], DESC)') == "B|A|C"
    top = 'X = CONCATENATEX(TOPN(2, VALUES(Product[Name]), [Total]), Product[Name], ", ")'
    assert run(tiny, [top], ["'Date'[Year]"]) == [(2023, "A, B"), (2024, "A, B")]
    ranked = 'X = CONCATENATEX(TOPN(2, VALUES(Product[Name]), [Total]), Product[Name], ", ", [Total], DESC)'
    assert run(tiny, [ranked], ["'Date'[Year]"]) == [(2023, "A, B"), (2024, "B, A")]  # 2023 is a tie
    assert one(tiny, 'X = CONCATENATEX(VALUES(Sales[Channel]), Sales[Channel], "+")') == "Online+Store"
    assert run(tiny, ['X = CONCATENATEX(Product, Product[Color], "")'], ["Product[Category]"]) == [
        ("Bikes", "BlueRed"), ("Parts", "BlueRed")]


# -- date boundaries --------------------------------------------------------

def test_first_last_start_and_end_of_period(tiny):
    month = ["'Date'[Year]", "'Date'[MonthNo]"]
    # The only sale on the last day of a month is 29 February 2024; on the first day, 1 July 2023.
    assert run(tiny, ["X = CALCULATE([Total], LASTDATE('Date'[Date]))"], month) == [(2024, 2, 600)]
    assert run(tiny, ["X = CALCULATE([Total], FIRSTDATE('Date'[Date]))"], month) == [(2023, 7, 100)]
    assert run(tiny, ["X = CLOSINGBALANCEMONTH([Total], 'Date'[Date])"], month) == [(2024, 2, 600)]
    assert run(tiny, ["X = CALCULATE([Total], STARTOFMONTH('Date'[Date]))"], month) == [(2023, 7, 100)]
    # The end of the month is the end of the calendar month, even when the context stops earlier.
    early_feb = ["'Date'[Date] >= DATE(2024, 2, 1)", "'Date'[Date] <= DATE(2024, 2, 15)"]
    assert one(tiny, "X = CALCULATE([Total], ENDOFMONTH('Date'[Date]))", early_feb) == 600
    assert run(tiny, ["X = CALCULATE([Total], LASTDATE('Date'[Date]))"], [], early_feb) == []


def test_date_boundaries_as_values(tiny):
    import datetime as dt

    rows = run(tiny, ["F = FIRSTDATE('Date'[Date])", "L = LASTDATE('Date'[Date])", "E = ENDOFMONTH('Date'[Date])",
                      "S = STARTOFQUARTER('Date'[Date])"], ["'Date'[Year]"], ["'Date'[MonthNo] = 2"])
    assert rows == [
        (2023, dt.date(2023, 2, 1), dt.date(2023, 2, 28), dt.date(2023, 2, 28), dt.date(2023, 1, 1)),
        (2024, dt.date(2024, 2, 1), dt.date(2024, 2, 29), dt.date(2024, 2, 29), dt.date(2024, 1, 1)),
    ]
    assert one(tiny, "E = ENDOFYEAR('Date'[Date])", ["'Date'[Year] = 2023"]) == dt.date(2023, 12, 31)


# -- calculation groups -----------------------------------------------------
# Totals: 2023 650 (9 units), 2024 1050 (16 units), all 1700 (25 units).

def test_grouping_by_a_calculation_group_shows_each_item(tiny):
    rows = run(tiny, ["Total", "Qty"], ["'Time Calc'[Item]"])
    assert rows == [("Current", 1700, 25), ("Double", 3400, 50), ("PY", 650, 9),
                    ("Weighted", 1700, 250), ("YTD", 1050, 16)]
    rows = run(tiny, ["Total"], ["'Date'[Year]", "'Time Calc'[Item]"])
    assert rows == [
        (2023, "Current", 650), (2023, "Double", 1300), (2023, "Weighted", 650), (2023, "YTD", 650),
        (2024, "Current", 1050), (2024, "Double", 2100), (2024, "PY", 650), (2024, "Weighted", 1050),
        (2024, "YTD", 1050),
    ]
    by_ordinal = run(tiny, ["Total"], ["'Time Calc'[Ordinal]"])
    assert by_ordinal == [(0, 1700), (1, 650), (2, 1050), (3, 3400), (4, 1700)]


def test_filtering_a_calculation_group_applies_one_item(tiny):
    assert run(tiny, ["Total"], ["'Date'[Year]"], ["'Time Calc'[Item] = \"PY\""]) == [(2024, 650)]
    rows = run(tiny, ["Total"], ["'Time Calc'[Item]"], ['\'Time Calc\'[Item] IN {"PY", "Double"}'])
    assert rows == [("Double", 3400), ("PY", 650)]
    with pytest.raises(CompileError, match="selects 2 calculation items"):
        run(tiny, ["Total"], [], ['\'Time Calc\'[Item] IN {"PY", "YTD"}'])
    assert run(tiny, ['X = CALCULATE([Total], \'Time Calc\'[Item] = "PY")'], ["'Date'[Year]"]) == [(2024, 650)]


def test_calculation_items_apply_to_measure_references(tiny):
    rows = run(tiny, ["X = [Total] + [Qty]"], ["'Time Calc'[Item]"], ['\'Time Calc\'[Item] IN {"Current", "Double", "Weighted"}'])
    assert rows == [("Current", 1725), ("Double", 3450), ("Weighted", 1950)]
    # The item is applied once, to the measure asked for: Double doubles the ratio itself.
    rows = run(tiny, ["YoY %"], ["'Date'[Year]"], ["'Time Calc'[Item] = \"Double\""])
    assert rows == [(2024, pytest.approx(2 * 400 / 650))]
    names = run(tiny, ['X = SELECTEDVALUE(\'Time Calc\'[Item], "none")'], ["'Time Calc'[Item]"])
    assert [r[1] for r in names] == ["Current", "Double", "PY", "Weighted", "YTD"]
    assert one(tiny, 'X = SELECTEDVALUE(\'Time Calc\'[Item], "none")') == "none"


def test_dax_query_over_a_calculation_group(tiny):
    rows = tiny.run_dax("""EVALUATE SUMMARIZECOLUMNS('Time Calc'[Item],
        TREATAS({"YTD", "PY"}, 'Time Calc'[Item]), "T", [Total])""", True).records()
    assert rows == [{"Time Calc[Item]": "PY", "[T]": 650}, {"Time Calc[Item]": "YTD", "[T]": 1050}]


def test_calculation_group_items_are_validated(tiny, tmp_path):
    import shutil

    from opentabular import Project

    assert not [i for i in tiny.validate() if "Time Calc" in i.where]
    root = tmp_path / "broken"
    shutil.copytree(tiny.root, root)
    model = root / "definition" / "model.tmdl"
    model.write_text(model.read_text().replace(
        "calculationItem Double = SELECTEDMEASURE() * 2", "calculationItem Double = SELECTEDMEASURE() * [Nope]"))
    found = [(i.level, i.where) for i in Project.load(root).validate()]
    assert ("error", "'Time Calc' item 'Double'") in found


# -- query shape ------------------------------------------------------------

def test_order_and_limit(tiny):
    rows = run(tiny, ["Total"], ["Product[Name]"], order_by=["Total desc"], limit=2)
    assert rows == [("B", 900), ("A", 600)]


def test_dimension_only_query(tiny):
    assert run(tiny, [], ["Product[Category]"]) == [("Bikes",), ("Parts",)]


def test_output_names_disambiguate(tiny):
    q = Query(["Total"], ["Product[ProductKey]", "Sales[ProductKey]"])
    names = [c.name for c in tiny.compile(q).columns]
    assert names == ["Product[ProductKey]", "Sales[ProductKey]", "Total"]


# -- errors -----------------------------------------------------------------

@pytest.mark.parametrize("measures, group_by, filters, message", [
    (["Nope"], [], [], "unknown measure"),
    (["Total"], ["Product[Nope]"], [], "Unknown column"),
    (["Total"], [], ["Nope[x] = 1"], "unknown table"),
    (["Total"], [], ["1 = 1"], "condition on a column"),
    (["Loop A"], [], [], "circular reference"),
    (["X = Sales[Qty] * 2"], [], [], "without an aggregation"),
    (["X = SUM(Sales[Qty]"], [], [], "expected"),
    ([], [], [], "at least one"),
])
def test_invalid_queries(tiny, measures, group_by, filters, message):
    with pytest.raises(CompileError, match=message):
        tiny.compile(Query(measures, group_by, filters), allow_adhoc_measures=True)


@pytest.mark.parametrize("dax", [
    "X = SUMX(VALUES(Product[Category]), SUMX(VALUES(Product[Color]), [Total]))",
    "X = CALCULATE(AVERAGEX(VALUES('Date'[MonthNo]), [Total]), SAMEPERIODLASTYEAR('Date'[Date]))",
    "X = CALCULATE([Total], FILTER(VALUES('Date'[MonthNo]), [Total] > 100), SAMEPERIODLASTYEAR('Date'[Date]))",
    "X = CALCULATE([Total], OFFSET(-1, ALLSELECTED(Product[Name])))",        # window functions
    "X = RANKX(Sales, [Total])",                              # ranking rows of a table without a key
    "X = CALCULATE([YTD], DATESYTD('Date'[Date]))",           # to-date inside to-date
])
def test_unsupported_dax_is_reported_not_miscompiled(tiny, dax):
    with pytest.raises(UnsupportedError):
        tiny.compile(Query([dax]), allow_adhoc_measures=True)


def test_ad_hoc_measures_can_be_disabled(tiny):
    with pytest.raises(CompileError, match="ad-hoc measures are disabled"):
        tiny.compile(Query(["X = SUM(Sales[Qty])"]))
