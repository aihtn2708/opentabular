"""The same query compiles to the same SQL in every run, whatever Python's
hash seed: generated SQL can be diffed, cached and reviewed."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = """
import json
from opentabular import Project, Query
p = Project.load(PROJECT)
queries = [(["% of All Products", "Sales YoY %"], ["'Date'[Year]", "Customer[Country]"]),
           (["Top 3 Products Sales", "Product Rank"], ["Product[Product]"])]
print(json.dumps([p.compile(Query(m, g, ['Product[Color] <> "Red"'])).sql for m, g in queries]))
""".replace("PROJECT", repr(str(ROOT / "examples" / "sales")))


def test_sql_does_not_depend_on_the_hash_seed():
    outputs = set()
    for seed in ("1", "2", "3"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        out = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, env=env, check=True)
        outputs.add(out.stdout)
    assert len(outputs) == 1 and json.loads(outputs.pop())
