"""Questions in plain language, answered with the model's own measures."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from opentabular import Project, Query
from opentabular.selfservice.ask import AskError, ask, catalogue, interpret
from opentabular.security import Identity

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def project():
    return Project.load(ROOT / "examples" / "sales")


@pytest.mark.parametrize("question,understood", [
    ("total sales by category in 2024", "Total Sales by Category, where 'Date'[Year] = 2024, largest first"),
    ("top 3 products by gross margin", "Gross Margin by Product, largest first, first 3"),
    ("revenue by country", "Total Sales by Country, largest first"),
    ("monthly sales trend for bikes", "Total Sales by Year Month, where 'Product'[Category] = \"Bikes\""),
    ("how many orders in Vietnam", "Orders, where 'Customer'[Country] = \"Vietnam\""),
    ("which country has the highest sales", "Total Sales by Country, largest first, first 1"),
    ("sales and orders by segment and country", "Total Sales, Orders by Segment and Country, largest first"),
    ("quantity of red bikes sold in 2023",
     "Total Quantity, where 'Product'[Color] = \"Red\" and 'Product'[Category] = \"Bikes\" and 'Date'[Year] = 2023"),
    ("bottom 2 customers by revenue in 2024",
     "Total Sales by Customer, where 'Date'[Year] = 2024, smallest first, first 2"),
    ("profit by product category", "Gross Margin by Category, largest first"),
    ("orders by month", "Orders by Year Month"),
    ("sales in 2023 and 2024 by year", "Total Sales by Year, where 'Date'[Year] IN {2023, 2024}"),
])
def test_keyword_reading(project, question, understood):
    assert ask(project, question, use_ai=False)["understood"] == understood


def test_answers_match_the_semantic_query(project):
    got = ask(project, "top 3 products by gross margin", use_ai=False)
    want = project.run(Query(["Gross Margin"], ["Product[Product]"], [], ["Gross Margin desc"], 3))
    assert got["rows"] == want.rows and got["engine"] == "keywords"
    assert [c["name"] for c in got["columns"]] == ["Product", "Gross Margin"]


def test_unanswerable_questions_say_what_the_model_has(project):
    with pytest.raises(AskError, match=r"Try naming one, for example: \[Total Sales\]"):
        ask(project, "what is the weather", use_ai=False)
    with pytest.raises(AskError, match='No measure matches "average discount"'):
        ask(project, "average discount by channel", use_ai=False)
    with pytest.raises(AskError, match="ask a question"):
        ask(project, "   ", use_ai=False)


def test_values_come_from_what_the_viewer_may_see(project):
    viewer = Identity("v", ["Vietnam Sales"])
    cat = catalogue(project, viewer)
    country = next(c for c in cat.columns if c["ref"] == "'Customer'[Country]")
    assert country["values"] == ["Vietnam"]
    # Another country is not a known value for this viewer, so it is not read as a filter.
    plan = interpret("orders in Thailand", cat)
    assert plan.filters == [] and "thailand" in plan.notes[-1]
    assert ask(project, "orders by country", viewer, use_ai=False)["rows"] == [("Vietnam", 166)]


# ---- an OpenAI-compatible service, faked -------------------------------------

class FakeAI:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"body": body, "auth": self.headers.get("Authorization")})
                reply = fake.replies.pop(0)
                if isinstance(reply, int):
                    data = json.dumps({"error": {"message": "response_format is not supported"}}).encode()
                    self.send_response(reply)
                else:
                    data = json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def ai_project(monkeypatch):
    p = Project.load(ROOT / "examples" / "sales")

    def use(fake, key=None):
        p.config = {**p.config, "ai": {"base_url": fake.url, "model": "tiny", "api_key_env": "TEST_AI_KEY"}}
        if key:
            monkeypatch.setenv("TEST_AI_KEY", key)
        return p
    return use


def test_ai_answer_is_checked_and_corrected(ai_project):
    fake = FakeAI([
        json.dumps({"measures": ["Net Revenue"], "group_by": []}),  # not a measure: corrected once
        "Sure! " + json.dumps({"measures": ["total sales"], "group_by": ["Customer[Country]"],
                               "filters": ["'Date'[Year] = 2024"], "order_by": ["Total Sales desc"], "limit": 2,
                               "explanation": "Revenue per country in 2024."}),
    ])
    try:
        r = ask(ai_project(fake, "sk-test"), "where did we sell most last year?")
    finally:
        fake.close()
    assert r["engine"] == "ai:tiny" and r["explanation"] == "Revenue per country in 2024."
    assert r["query"] == {"measures": ["Total Sales"], "group_by": ["'Customer'[Country]"],
                          "filters": ["'Date'[Year] = 2024"], "order_by": ["Total Sales desc"], "limit": 2}
    assert [row[0] for row in r["rows"]] == ["Vietnam", "Thailand"]
    first, second = fake.requests
    assert first["auth"] == "Bearer sk-test" and first["body"]["response_format"] == {"type": "json_object"}
    system = first["body"]["messages"][0]["content"]
    assert "[Total Sales]: Revenue after discount." in system and "values: Accessories, Bikes, Clothing" in system
    assert "is not a measure of the model" in second["body"]["messages"][-1]["content"]


def test_ai_without_json_mode_and_failures_fall_back(ai_project):
    fake = FakeAI([400, json.dumps({"measures": ["Orders"]})])
    try:
        r = ask(ai_project(fake), "orders")
    finally:
        fake.close()
    assert r["rows"] == [(Project.load(ROOT / "examples" / "sales").run(Query(["Orders"])).rows[0][0],)]
    assert "response_format" not in fake.requests[1]["body"]
    # Two bad answers in a row: the keyword reader answers and says so.
    fake = FakeAI([json.dumps({"measures": ["Nope"]}), json.dumps({"filters": ["Nope[x] = 1"], "measures": ["Orders"]})])
    try:
        r = ask(ai_project(fake), "orders by country")
    finally:
        fake.close()
    assert r["engine"] == "keywords" and "keyword reader answered instead" in r["notes"][0]
    # An unreachable service also falls back.
    class Gone:
        url = "http://127.0.0.1:9/v1"
    r = ask(ai_project(Gone), "orders by country")
    assert r["engine"] == "keywords" and "could not be reached" in r["notes"][0]


def test_ai_can_decline(ai_project):
    fake = FakeAI([json.dumps({"error": "The model has no weather data."})])
    try:
        r = ask(ai_project(fake), "orders")  # the keyword reader still answers
    finally:
        fake.close()
    assert "The model has no weather data." in r["notes"][0]
