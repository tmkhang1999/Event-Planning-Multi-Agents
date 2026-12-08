"""Gold set for the chat SQL agent, on the fake PlanZ database.

Offline: every reference query and every few-shot example passes the guard and runs, and the reference
queries return the expected rows (so the expectations and the fake data agree).
Live (PLANZ_LIVE_EVAL=1 and OPENAI_API_KEY): the real agent answers each question, in English and in
Vietnamese (PLANZ_GOLD_LANG=en or vi for one); the rows of its final query must match. Run it before and after a prompt or loop change and compare the pass counts.
"""
import json
import os
import re
from pathlib import Path

import pytest

from conftest import import_graph_module
from fake_planz import ME, PROJECT, make_fake_db
from modules.services import llm

GOLD = json.loads((Path(__file__).parent / "sql_gold.json").read_text(encoding="utf-8"))
guard = import_graph_module("modules.services.graphs.event_database.sql_guard")
examples_mod = import_graph_module("modules.services.graphs.event_database.examples")


def _norm(value):
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}"
    return " ".join(str(value).lower().split())


def rows_match(expected, rows) -> tuple[bool, str]:
    """Same number of rows, and each expected row's values all appear in a different result row."""
    rows = [list(r.values()) if isinstance(r, dict) else list(r) for r in rows or []]
    if len(rows) != len(expected):
        return False, f"expected {len(expected)} rows, got {len(rows)}: {rows[:5]}"
    left = [[_norm(v) for v in r] for r in rows]
    for want in expected:
        want = [_norm(v) for v in want]
        hit = next((i for i, r in enumerate(left) if all(r.count(v) >= want.count(v) for v in want)), None)
        if hit is None:
            return False, f"no row has {want}; rows: {rows[:5]}"
        left.pop(hit)
    return True, ""


def count_named(expected, rows) -> bool:
    """The reference is one row holding a count, and the result lists that many rows by title: the chat
    answers a small count with the rows themselves (query_builder.SMALL_COUNT)."""
    rows = [list(r.values()) if isinstance(r, dict) else list(r) for r in rows or []]
    if len(expected or []) != 1 or not rows or len(rows) > 10:
        return False
    if not all(r and isinstance(r[0], str) and r[0].strip() for r in rows):
        return False
    return _norm(len(rows)) in [_norm(v) for v in expected[0] if isinstance(v, (int, float)) and not isinstance(v, bool)]


def matches_case(case, rows) -> tuple[bool, str]:
    """rows_match against 'expect', or against any answer listed in 'expect_any'."""
    reasons = []
    for expected in case.get("expect_any") or [case["expect"]]:
        ok, why = rows_match(expected, rows)
        if ok:
            return True, ""
        reasons.append(why)
    return False, " | ".join(reasons)


def test_rows_match():
    assert rows_match([["Venue", 100]], [{"t": "venue", "b": 100.0, "extra": 1}])[0]
    assert not rows_match([["Venue"]], [{"t": "Venue"}, {"t": "Catering"}])[0]
    assert not rows_match([["A"], ["A"]], [{"t": "A"}, {"t": "B"}])[0]
    assert count_named([[2]], [{"t": "A"}, {"t": "B"}]) and not count_named([[3]], [{"t": "A"}, {"t": "B"}])
    assert not count_named([[1]], [{"n": 1}])


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return make_fake_db(tmp_path_factory.mktemp("gold") / "planz.sqlite")


def _allowed(db):
    return db.get_usable_table_names()


@pytest.mark.parametrize("case", GOLD["cases"], ids=lambda c: c["id"])
def test_reference_query_returns_the_expected_rows(case, db):
    checked = guard.check_sql(case["sql"], project_id=PROJECT, allowed_tables=_allowed(db))
    assert checked["ok"], checked["problems"]
    ok, why = matches_case(case, db._execute(checked["sql"]))
    assert ok, why


def test_cases_are_well_formed():
    ids = [c["id"] for c in GOLD["cases"]]
    assert len(ids) == len(set(ids))
    for case in GOLD["cases"]:
        assert case["question_vi"].strip() and case["level"] in ("basic", "hard"), case["id"]
        assert ("expect" in case) != ("expect_any" in case), case["id"]


@pytest.mark.parametrize("example", examples_mod.sql_examples, ids=lambda e: e["input"][:40])
def test_every_example_runs_on_the_fake_db(example, db):
    """Parsing is not enough: two examples parsed fine but read a missing column or counted the wrong rows."""
    q = example["query"].replace("{workspace_link}", "https://app.example/tasks/").replace("{user_id}", str(ME))
    q = re.sub(r"\bY\b", "1", re.sub(r"\bX\b", str(PROJECT), q))  # Y: a milestone id in two examples
    checked = guard.check_sql(q, project_id=PROJECT, allowed_tables=_allowed(db))
    assert checked["ok"], checked["problems"]
    db._execute(checked["sql"])


def test_members_example_lists_people_not_one_count(db):
    q = next(e for e in examples_mod.sql_examples if e["input"].startswith("Who is working"))["query"]
    rows = db._execute(q.replace("'X'", str(PROJECT)).strip().rstrip(";"))
    assert len(rows) == 4 and {r["total_event_members"] for r in rows} == {4}


LANGS = [lang for lang in ("en", "vi") if os.getenv("PLANZ_GOLD_LANG", lang) == lang]


@pytest.mark.live
@pytest.mark.skipif(os.getenv("PLANZ_LIVE_EVAL") != "1" or not llm.configured(),
                    reason="live eval: set PLANZ_LIVE_EVAL=1 and OPENAI_API_KEY or PLANZ_LLM_BASE_URL")
@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("case", GOLD["cases"], ids=lambda c: c["id"])
def test_live_agent_matches_the_gold_rows(case, lang, db, tmp_path):
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    memory = import_graph_module("modules.services.graphs.event_database.memory")
    bot = mod.EventChatbot(os.getenv("PLANZ_EVAL_MODEL", "gpt-6-luna"), db,
                           memory=memory.ConversationMemory(str(tmp_path / "m.sqlite")))
    question = case["question_vi"] if lang == "vi" else case["question"]
    out = bot.answer_with_details(f"gold-{case['id']}-{lang}", question, GOLD["project_id"], GOLD["user_id"],
                                  "https://app.example/tasks/")
    ok, why = matches_case(case, out["rows"])
    assert ok, f"{why}\ntool: {out.get('tool')}\nSQL: {out['query']}"
