"""Ask in plain language, answered only with the model's own measures.

A question is turned into a semantic query: measures by name, columns to
group by, filters on columns, an order and a limit. It never becomes SQL or
new DAX, so an answer can only use definitions the model's owners wrote and
is subject to the viewer's row- and object-level security. The reply says
how the question was read, so people can check it.

Two interpreters:

- `keywords` (always available, free, offline): matches the words of the
  question against measure and column names, descriptions and the values
  of text columns. Good for "sales by category in 2024" or "top 5 products
  by margin".
- an AI model behind any OpenAI-compatible API, for questions phrased more
  freely. That includes free options: a local model through Ollama, or the
  free tiers of hosted providers. Configure it in opentabular.yml:

      ai:
        base_url: http://localhost:11434/v1     # Ollama
        model: llama3.1
        api_key_env: OPENAI_API_KEY             # only when the API needs a key

  or with OTAB_AI_BASE_URL, OTAB_AI_MODEL and OTAB_AI_KEY. The model sees
  the names and descriptions of measures and columns, and up to 30 values of
  each short text column (it sees no other data). Its answer is checked like
  any query; when it names an unknown measure or a filter does not compile,
  it is told why and gets one more try. If the AI cannot be reached, the
  keyword interpreter answers instead.
"""
from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from opentabular.engine import CompileError, Query

_STOP = frozenset((
    "a an the of in on for to by per and or with is are was were what which who how much many show me "
    "give list tell all total each every our my their its from at as be do does did there this that these those "
    "please can could would you i we it value values number numbers than over across between"
).split())
_SYNONYMS = {
    "revenue": ["sales"], "turnover": ["sales"], "income": ["sales"], "sold": ["sales", "quantity"],
    "profit": ["margin"], "earnings": ["margin"], "qty": ["quantity"], "units": ["quantity"],
    "volume": ["quantity"], "clients": ["customers"], "client": ["customer"], "buyers": ["customers"],
    "purchases": ["orders"], "transactions": ["orders"], "items": ["products"], "nation": ["country"],
    "region": ["country"], "kind": ["category"], "type": ["category"], "colour": ["color"],
}
_GROUP_WORDS = {"by", "per", "each", "every", "across", "split", "breakdown", "which", "what"}
_GRAINS = {  # word -> column name words to look for, most specific first
    "monthly": ["year month", "month"], "month": ["year month", "month"], "months": ["year month", "month"],
    "trend": ["year month", "month", "date"], "time": ["year month", "month", "date"],
    "yearly": ["year"], "annual": ["year"], "year": ["year"], "years": ["year"],
    "quarterly": ["quarter"], "quarter": ["quarter"], "quarters": ["quarter"],
    "daily": ["date"], "day": ["date"], "days": ["date"], "weekly": ["week"],
}
_TOP = {"top": "desc", "best": "desc", "highest": "desc", "largest": "desc", "biggest": "desc", "most": "desc",
        "bottom": "asc", "worst": "asc", "lowest": "asc", "smallest": "asc", "least": "asc", "fewest": "asc"}
MAX_VALUES = 200  # text columns with more distinct values are not indexed
MAX_COLUMNS = 60


class AskError(Exception):
    pass


@dataclass
class Plan:
    measures: list[str] = field(default_factory=list)
    group_by: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    order_by: list[str] = field(default_factory=list)
    limit: int | None = None
    explanation: str = ""
    engine: str = "keywords"
    notes: list[str] = field(default_factory=list)

    def query(self) -> Query:
        return Query(list(self.measures), list(self.group_by), list(self.filters), list(self.order_by), self.limit)

    def as_dict(self) -> dict:
        return {"measures": self.measures, "group_by": self.group_by, "filters": self.filters,
                "order_by": self.order_by, "limit": self.limit}


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------

def _stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _tokens(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[0-9]+(?:\.[0-9]+)?%?|[^\W_]+|%", text.casefold())]


def _literal(value) -> str:
    if value is None:
        return "BLANK()"
    if isinstance(value, bool):
        return "TRUE()" if value else "FALSE()"
    if isinstance(value, (int, float)):
        return repr(value)
    if hasattr(value, "year") and hasattr(value, "month"):
        return f"DATE({value.year}, {value.month}, {value.day})"
    return '"' + str(value).replace('"', '""') + '"'


def _condition(ref: str, values: list) -> str:
    if len(values) == 1:
        return f"{ref} = {_literal(values[0])}"
    return f"{ref} IN {{{', '.join(_literal(v) for v in values)}}}"


# ---------------------------------------------------------------------------
# What the viewer can ask about
# ---------------------------------------------------------------------------

@dataclass
class Catalogue:
    measures: list[dict]
    columns: list[dict]  # ref, name, table, type, description, values (text columns only)

    def text(self) -> str:
        """The catalogue as the AI model sees it."""
        lines = ["Measures (use these names exactly):"]
        for m in self.measures:
            lines.append(f"- [{m['name']}]" + (f": {m['description']}" if m.get("description") else ""))
        lines.append("")
        lines.append("Columns (use these references exactly):")
        for c in self.columns:
            line = f"- {c['ref']} ({c['type']})"
            if c.get("description"):
                line += f": {c['description']}"
            if c.get("values"):
                shown = c["values"][:30]
                line += "; values: " + ", ".join(str(v) for v in shown) + (", ..." if len(c["values"]) > 30 else "")
            lines.append(line)
        return "\n".join(lines)


_cache_lock = threading.Lock()


def catalogue(project, identity=None) -> Catalogue:
    """Measures and columns the viewer can see, with the values of short
    text columns (read under the viewer's row-level security)."""
    roles = tuple(sorted(identity.roles)) if identity and not identity.admin else ()
    key = (roles, identity.name if identity else None)
    with _cache_lock:
        cache = project.__dict__.setdefault("_ask_catalogues", {})  # dropped with the project on reload
        if key in cache:
            return cache[key]
    info = project.describe(identity=identity)
    columns = []
    for t in info["tables"]:
        if t.get("calculation_items") is not None:
            continue
        for c in t["columns"]:
            columns.append({**c, "table": t["name"]})
    indexed = 0
    for c in columns:
        if c["type"] != "string" or indexed >= MAX_COLUMNS:
            continue
        indexed += 1
        try:
            r = project.run(Query([], [c["ref"]], [], [], MAX_VALUES + 1), identity=identity)
        except CompileError:
            continue
        if len(r.rows) <= MAX_VALUES:
            c["values"] = [row[0] for row in r.rows if row[0] not in (None, "")]
    cat = Catalogue(info["measures"], columns)
    with _cache_lock:
        if len(cache) > 64:
            cache.clear()
        cache[key] = cat
    return cat


# ---------------------------------------------------------------------------
# The keyword interpreter
# ---------------------------------------------------------------------------

def _find(words: list[str], phrase: list[str], taken: set[int]) -> list[int] | None:
    n = len(phrase)
    if not n:
        return None
    for i in range(len(words) - n + 1):
        span = range(i, i + n)
        if words[i:i + n] == phrase and not taken & set(span):
            return list(span)
    return None


def interpret(question: str, cat: Catalogue) -> Plan:
    plan = Plan()
    words = _tokens(question)
    if not words:
        raise AskError("ask a question about the data, for example: sales by category in 2024")
    taken: set[int] = set()
    synonyms = {_stem(k): [_stem(a) for a in v] for k, v in _SYNONYMS.items()}

    where: dict[str, int] = {}  # measure -> position in the question

    def free(i: int) -> bool:
        return i not in taken and words[i] not in _STOP

    # 1. "top 5", "bottom 3": a direction and a limit
    direction = None
    for i, w in enumerate(words):
        if w in _TOP:
            direction = _TOP[w]
            if i + 1 < len(words) and words[i + 1].isdigit():
                plan.limit = max(1, min(int(words[i + 1]), 5000))
                taken.add(i + 1)
            taken.add(i)
            break

    # 2. values of text columns ("bikes", "viet nam") and years -> filters
    chosen: dict[str, list] = {}
    for c in sorted(cat.columns, key=lambda c: -len(c.get("values") or [])):
        for v in c.get("values") or []:
            phrase = _tokens(str(v))
            if not phrase or all(p in _STOP for p in phrase) or (len(phrase) == 1 and len(phrase[0]) < 2):
                continue
            span = _find(words, phrase, taken)
            if span is not None:
                taken |= set(span)
                chosen.setdefault(c["ref"], []).append(v)
    year_col = next((c for c in cat.columns if c["name"].casefold() == "year"), None)
    for i, w in enumerate(words):
        if i not in taken and re.fullmatch(r"(19|20)\d\d", w) and year_col is not None:
            chosen.setdefault(year_col["ref"], []).append(int(w) if year_col["type"] == "int64" else w)
            taken.add(i)
    for ref, vals in chosen.items():
        plan.filters.append(_condition(ref, vals))

    # 4. columns to group by: after "by", "per", "each", "which"..., or a time grain word
    def column_at(i: int) -> tuple[dict, list[int]] | None:
        options = []
        for c in cat.columns:
            for phrase in (_tokens(c["table"]) + _tokens(c["name"]), _tokens(c["name"])):
                n = len(phrase)
                if words[i:i + n] == phrase and not taken & set(range(i, i + n)):
                    options.append((n, c, list(range(i, i + n))))
        if not options:
            return None
        options.sort(key=lambda o: (-o[0], o[1]["type"] != "string"))
        return options[0][1], options[0][2]

    def group(c: dict) -> None:
        if c["ref"] not in plan.group_by:
            plan.group_by.append(c["ref"])

    for i, w in enumerate(words):
        if w in _GROUP_WORDS or w == "list" or (w in _TOP and i in taken):
            j = i + 1
            while j < len(words) and (words[j] in ("the", "a", "each", "every", "of") or
                                      (j in taken and words[j].isdigit())):
                j += 1
            grain = None
            if j < len(words) and j not in taken:
                grain = next((c for want in _GRAINS.get(words[j], [])
                              for c in cat.columns if " ".join(_tokens(c["name"])) == want), None)
            hit = (grain, [j]) if grain else column_at(j) if j < len(words) else None
            if hit:
                group(hit[0])
                taken |= set(hit[1]) | ({i} if w not in _TOP else set())
                # "by segment and country"
                k = hit[1][-1] + 1
                while k + 1 < len(words) and words[k] in ("and", "then"):
                    more = column_at(k + 1)
                    if not more:
                        break
                    group(more[0])
                    taken |= set(more[1]) | {k}
                    k = more[1][-1] + 1
    # 4b. measures named in full, longest names first
    for m in sorted(cat.measures, key=lambda m: -len(_tokens(m["name"]))):
        span = _find(words, _tokens(m["name"]), taken)
        if span is not None:
            taken |= set(span)
            plan.measures.append(m["name"])
            where[m["name"]] = span[0]

    for i, w in enumerate(words):
        if i in taken or w not in _GRAINS:
            continue
        for want in _GRAINS[w]:
            grain_col: dict | None = next((c for c in cat.columns if " ".join(_tokens(c["name"])) == want), None)
            if grain_col is not None:
                group(grain_col)
                taken.add(i)
                break

    # 5. other measures, from the words left: "sales and orders", "revenue"
    generic = {"total", "average", "avg", "sum", "count", "amount", "value", "%", "rate", "all", "number"}
    for _round in range(3):
        left = {i: w for i, w in enumerate(words) if free(i) and w not in _GROUP_WORDS and w not in _GRAINS}
        if not left:
            break
        pool = set(left.values()) | {a for w in left.values() for a in synonyms.get(w, [])}
        best, best_score = None, 0.0
        for m in cat.measures:
            if m["name"] in plan.measures:
                continue
            nw = {w for w in _tokens(m["name"]) if w not in _STOP} or set(_tokens(m["name"]))
            hits = nw & pool
            if not hits or hits <= generic:
                continue
            desc = set(_tokens(m.get("description") or "")) & pool
            # Prefer names the question covers fully, then shorter (more basic) names.
            score = len(hits) / len(nw) + 0.1 * len(hits) + 0.02 * len(desc) - 0.001 * len(nw)
            if score > best_score:
                best, best_score, best_words = m, score, hits
        if best is None:
            break
        plan.measures.append(best["name"])
        where[best["name"]] = min((i for i, w in left.items() if w in best_words or
                                   set(synonyms.get(w, [])) & best_words), default=len(words))
        for i, w in left.items():
            if w in best_words or set(synonyms.get(w, [])) & best_words or (w in generic and w in
                                                                               set(_tokens(best["name"]))):
                taken.add(i)

    plan.measures.sort(key=lambda m: where.get(m, len(words)))
    unused = [w for i, w in enumerate(words) if free(i) and w not in _GRAINS and w not in _TOP
              and w not in _GROUP_WORDS and w not in ("list", "and", "has", "have", "had", "did", "sold")]
    if not plan.measures and not plan.group_by:
        names = ", ".join(f"[{m['name']}]" for m in cat.measures[:8])
        raise AskError("I could not match this to a measure or a column of the model. "
                       f"Try naming one, for example: {names}")
    if not plan.measures and unused:
        names = ", ".join(f"[{m['name']}]" for m in cat.measures[:8])
        raise AskError(f"No measure matches \"{' '.join(dict.fromkeys(unused))}\". "
                       f"The model has, for example: {names}")
    if not plan.measures:
        plan.notes.append("No measure was named, so this lists the values of the columns.")

    # 6. order: superlatives sort by the first measure; time runs in time order
    time_first = any(re.search(r"year|month|quarter|date|week", g, re.I) for g in plan.group_by[:1])
    if plan.measures and plan.group_by:
        if direction:
            plan.order_by = [f"{plan.measures[0]} {direction}"]
            if plan.limit is None and ("which" in words or "what" in words):
                plan.limit = 1
        elif time_first:
            plan.order_by = [plan.group_by[0]]
        else:
            plan.order_by = [f"{plan.measures[0]} desc"]
    elif plan.group_by:
        plan.order_by = [plan.group_by[0]]
    if unused:
        plan.notes.append("Words not used: " + ", ".join(dict.fromkeys(unused)) + ".")
    return plan


def describe_plan(plan: Plan) -> str:
    def col(ref: str) -> str:
        m = re.match(r"^'?(.*?)'?\[(.+)\]$", ref)
        return m.group(2) if m else ref

    text = ", ".join(plan.measures) if plan.measures else "the values"
    if plan.group_by:
        text += " by " + " and ".join(col(g) for g in plan.group_by)
    if plan.filters:
        text += ", where " + " and ".join(plan.filters)
    if plan.order_by and plan.measures and plan.group_by:
        o = plan.order_by[0]
        if o.endswith(" desc"):
            text += ", largest first"
        elif o.endswith(" asc"):
            text += ", smallest first"
    if plan.limit:
        text += f", first {plan.limit}"
    return text


# ---------------------------------------------------------------------------
# An AI model behind an OpenAI-compatible API
# ---------------------------------------------------------------------------

@dataclass
class AIConfig:
    base_url: str
    model: str
    api_key: str | None = None
    timeout: float = 60.0

    @classmethod
    def from_project(cls, config: dict) -> AIConfig | None:
        spec = config.get("ai") or {}
        if not isinstance(spec, dict):
            raise AskError("opentabular.yml: ai must be a mapping with base_url and model")
        base = os.environ.get("OTAB_AI_BASE_URL") or spec.get("base_url")
        model = os.environ.get("OTAB_AI_MODEL") or spec.get("model")
        if not base or not model:
            return None
        key = os.environ.get("OTAB_AI_KEY")
        if not key and spec.get("api_key_env"):
            key = os.environ.get(spec["api_key_env"])
        return cls(str(base).rstrip("/"), str(model), key, float(spec.get("timeout", 60)))


_SYSTEM = """You turn questions about business data into a query over a semantic model.
Reply with one JSON object and nothing else:
{"measures": ["<measure name>"], "group_by": ["'Table'[Column]"], "filters": ["<DAX condition on one column>"],
 "order_by": ["<measure name or column reference> desc|asc"], "limit": <number or null>,
 "explanation": "<one short sentence on how you read the question>"}
Rules:
- Use only the measure names and column references listed below, spelled exactly. Never write new formulas.
- A filter is a condition on one column, such as 'Product'[Category] = "Bikes",
  'Date'[Year] IN {2023, 2024} or 'Sales'[Quantity] >= 5. Use the listed values for text columns.
- Leave group_by empty for a single total. For "top N", order by the measure descending and set limit to N.
- For trends over time, group by the most suitable date column and order by it.
- If the model cannot answer the question, reply {"error": "<why, and what could be asked instead>"}."""


def _chat(cfg: AIConfig, messages: list[dict], json_mode: bool = True) -> str:
    body = {"model": cfg.model, "messages": messages, "temperature": 0}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(cfg.base_url + "/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    if cfg.api_key:
        req.add_header("Authorization", f"Bearer {cfg.api_key}")
    try:
        with urllib.request.urlopen(req, timeout=cfg.timeout) as r:
            reply = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        if json_mode and e.code in (400, 422) and "response_format" in detail:
            return _chat(cfg, messages, json_mode=False)  # an API without JSON mode
        raise AskError(f"the AI service answered {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise AskError(f"the AI service at {cfg.base_url} could not be reached: {e}") from None
    try:
        return reply["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise AskError("the AI service sent a reply in an unexpected shape") from None


def _parse_reply(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("the reply held no JSON object")
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise ValueError("the reply was not a JSON object")
    return data


def _plan_from(data: dict, cat: Catalogue) -> Plan:
    if data.get("error"):
        raise AskError(str(data["error"]))
    names = {m["name"].casefold(): m["name"] for m in cat.measures}
    refs = {_norm_ref(c["ref"]): c["ref"] for c in cat.columns}

    def strings(key: str) -> list[str]:
        v = data.get(key) or []
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError(f"{key} must be a list of strings")
        return [x.strip() for x in v if x.strip()]

    measures = []
    for m in strings("measures"):
        key = m.strip("[]").casefold()
        if key not in names:
            raise ValueError(f"[{m.strip('[]')}] is not a measure of the model; use only the listed names")
        measures.append(names[key])
    group_by = []
    for g in strings("group_by"):
        key = _norm_ref(g)
        if key not in refs:
            raise ValueError(f"{g} is not a listed column")
        group_by.append(refs[key])
    order_by = []
    for o in strings("order_by"):
        base, _, direction = o.rpartition(" ")
        if direction.lower() not in ("asc", "desc"):
            base, direction = o, "asc"
        base = base.strip()
        if base.strip("[]").casefold() in names:
            base = names[base.strip("[]").casefold()]
        elif _norm_ref(base) in refs:
            base = refs[_norm_ref(base)]
        else:
            continue  # an order on something not in the result is dropped
        order_by.append(f"{base} {direction.lower()}")
    limit = data.get("limit")
    if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        limit = None
    if not measures and not group_by:
        raise ValueError("name at least one measure or column")
    return Plan(measures, group_by, strings("filters"), order_by, min(limit, 5000) if limit else None,
                str(data.get("explanation") or "").strip())


def _norm_ref(ref: str) -> str:
    m = re.match(r"^\s*'?((?:[^'\[]|'')+?)'?\s*\[(.+)\]\s*$", ref)
    return (m.group(1).replace("''", "'") + "|" + m.group(2)).casefold() if m else ref.casefold()


def ask_ai(cfg: AIConfig, question: str, cat: Catalogue, project, identity=None) -> Plan:
    messages = [{"role": "system", "content": _SYSTEM + "\n\n" + cat.text()},
                {"role": "user", "content": question}]
    last = None
    for _attempt in range(2):
        text = _chat(cfg, messages)
        try:
            plan = _plan_from(_parse_reply(text), cat)
            project.compile(plan.query(), identity=identity)
            plan.engine = f"ai:{cfg.model}"
            return plan
        except (ValueError, CompileError) as e:
            last = e
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"That query cannot run: {e}. Reply with corrected JSON."}]
    raise AskError(f"the AI's query could not run: {last}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def plan_question(project, question: str, identity=None, use_ai: bool = True,
                  cat: Catalogue | None = None) -> tuple[str, Plan]:
    """How a question is read. Touches the database only to build the
    catalogue (when not given), so a server can call the AI without holding
    its database lock."""
    question = (question or "").strip()
    if not question:
        raise AskError("ask a question about the data, for example: sales by category in 2024")
    if len(question) > 1000:
        raise AskError("keep the question under 1,000 characters")
    cat = cat or catalogue(project, identity)
    cfg = AIConfig.from_project(project.config) if use_ai else None
    notes = []
    plan = None
    if cfg is not None:
        try:
            plan = ask_ai(cfg, question, cat, project, identity)
        except AskError as e:
            notes.append(f"The AI could not answer ({e}); the keyword reader answered instead.")
    if plan is None:
        plan = interpret(question, cat)
    plan.notes = notes + plan.notes
    return question, plan


def answer(project, question: str, plan: Plan, identity=None, max_rows: int = 5000) -> dict:
    q = plan.query()
    limit = min(plan.limit or max_rows, max_rows)
    q.limit = limit + 1
    result = project.run(q, identity=identity)
    return {
        "question": question,
        "understood": describe_plan(plan),
        "explanation": plan.explanation or None,
        "engine": plan.engine,
        "query": plan.as_dict(),
        "notes": plan.notes,
        "columns": [{"name": c.name, "kind": c.kind, "format": c.format_string, "source": c.source,
                     "trust": c.trust, "owner": c.owner} for c in result.meta],
        "rows": result.rows[:limit],
        "truncated": len(result.rows) > limit,
        "sql": result.sql,
    }


def ask(project, question: str, identity=None, use_ai: bool = True, max_rows: int = 5000) -> dict:
    """Read a question and run it."""
    text, plan = plan_question(project, question, identity, use_ai)
    return answer(project, text, plan, identity, max_rows)


def status(config: dict) -> dict:
    try:
        cfg = AIConfig.from_project(config)
    except AskError as e:
        return {"engine": "keywords", "problem": str(e)}
    return {"engine": "ai", "model": cfg.model} if cfg else {"engine": "keywords"}
