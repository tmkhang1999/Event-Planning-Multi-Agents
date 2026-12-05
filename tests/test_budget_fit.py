"""Budget floor before planning, and the revise loop when a generated schedule is over budget.

Written before the code (test-first). The floor uses only sourced per-guest and fixed prices; the loop
feeds exact numbers back to a reviser (the LLM in production, plain functions here) and never cuts
anything on its own when the reviser fails.
"""
import json
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import import_skipping_init
from modules.services.budget_fit import budget_feedback, check_budget_floor, fit_schedule_to_budget
from modules.services.schedule_ops import DEFAULT_HEADER, plan_total

TODAY = date(2026, 12, 2)


# ---------- floor ----------

def test_floor_too_low_gives_numbers_and_options():
    r = check_budget_floor("wedding_north", guests=250, budget_text="100tr")
    assert r["status"] == "too_low"
    assert r["floor"] == 125_000_000  # 250 guests x 500k, the low end of the sourced catering price
    assert r["shortfall"] == 25_000_000
    kinds = {o["kind"]: o for o in r["options"]}
    assert kinds["fewer_guests"]["guests"] == 200
    assert kinds["raise_budget"]["budget"] == 125_000_000
    assert "drop_sub_events" not in kinds  # catering belongs to the main party, dropping rites saves nothing
    assert r["not_covered"], "lines without a reference price must be named, the real floor is higher"
    assert r["message"].isascii()


def test_floor_ok_reports_what_is_left():
    r = check_budget_floor("wedding_north", guests=250, budget_text="300tr")
    assert r["status"] == "ok"
    assert r["left_for_other_lines"] == 175_000_000


def test_floor_range_budget_uses_upper_bound():
    assert check_budget_floor("wedding_north", guests=250, budget_text="100-130tr")["status"] == "ok"


@pytest.mark.parametrize("budget,guests,status", [
    (None, 250, "no_budget"),
    ("tuy", 250, "unreadable_budget"),
    ("300tr", None, "no_guest_count"),
])
def test_floor_cannot_check(budget, guests, status):
    r = check_budget_floor("wedding_north", guests=guests, budget_text=budget)
    assert r["status"] == status and r["message"]


def test_floor_without_reference_prices_says_so():
    r = check_budget_floor("tat_nien", guests=100, budget_text="1tr")
    assert r["status"] == "no_reference_prices"
    assert r["floor"] is None


def _write_template(tmp_path):
    t = {"id": "mini", "version": 1, "name": "Mini", "event_type": "party",
         "sub_events": [{"key": "main", "name": "Main", "offset_days": 0},
                        {"key": "extra", "name": "Extra", "offset_days": 1, "optional": True}],
         "tasks": [{"title": "Book", "sub_event": "main", "offset_days": -10}],
         "money": {"lines": [
             {"title": "Food", "basis": "per_guest", "sub_event": "main", "per_guest_low": 100000,
              "per_guest_high": 200000, "source": "test"},
             {"title": "Extra food", "basis": "per_guest", "sub_event": "extra", "per_guest_low": 50000,
              "per_guest_high": 80000, "source": "test"},
             {"title": "Hall", "basis": "fixed", "sub_event": "main", "amount": 2000000},
             {"title": "Other", "basis": "share", "share": 1.0}]}}
    (tmp_path / "mini.json").write_text(json.dumps(t), encoding="utf-8")
    return tmp_path


def test_floor_counts_fixed_lines_and_offers_dropping_optional_parts(tmp_path):
    d = _write_template(tmp_path)
    r = check_budget_floor("mini", guests=100, budget_text="15tr", directory=d)
    # 100 x 100k + 100 x 50k + 2tr hall
    assert r["floor"] == 17_000_000 and r["status"] == "too_low"
    drop = next(o for o in r["options"] if o["kind"] == "drop_sub_events")
    assert drop["sub_events"] == ["extra"] and drop["new_floor"] == 12_000_000 and drop["fits"] is True
    # (15tr - 2tr hall) / 150k per guest = 86 guests
    assert next(o for o in r["options"] if o["kind"] == "fewer_guests")["guests"] == 86
    # The user already left out the optional part: it is not in the floor.
    assert check_budget_floor("mini", guests=100, budget_text="15tr", sub_events=[], directory=d)["status"] == "ok"


# ---------- API ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    import sys
    sys.modules.pop("modules.routers.plan_router", None)
    router = import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_api_budget_check(client):
    r = client.post("/budget/check", json={"template_id": "wedding_north", "guests": 250, "budget": "100tr"})
    assert r.status_code == 200 and r.json()["data"]["status"] == "too_low"
    assert client.post("/budget/check", json={"template_id": "nope", "guests": 1, "budget": "1tr"}).status_code == 400


def test_api_create_blocks_a_budget_below_the_floor_unless_accepted(client):
    body = {"template_id": "wedding_north", "date": "2027-04-18", "guests": 250, "budget": "100tr"}
    r = client.post("/events", json=body)
    assert r.status_code == 400
    assert r.json()["detail"]["status"] == "too_low" and r.json()["detail"]["options"]
    r = client.post("/events", json={**body, "accept_low_budget": True})
    assert r.status_code == 201, r.text
    assert any("muc toi thieu" in w for w in r.json()["event"]["warnings"])


# ---------- revise loop ----------

def _tables(food="20000000"):
    head = list(DEFAULT_HEADER)
    return {"before_event_day": [head, ["Thue dia diem", "8", "4 tuan truoc", "10000000"],
                                 ["An uong", "10", "2 tuan truoc", food], ["Total", "0", "", "0"]],
            "on_event_day": [head, ["MC", "2", "", "5000000"], ["Total", "0", "", "0"]],
            "after_event_day": [head, ["Total", "0", "", "0"]]}


def _set_food(amount):
    return [{"operation": "update", "table": "before_event_day", "row_index": 2,
             "new_values": ["An uong", "10", "2 tuan truoc", amount]}]


class Reviser:
    """Records what it was shown and replays scripted answers."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def __call__(self, tables, feedback):
        self.seen.append(feedback)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_feedback_has_exact_numbers_largest_first():
    fb = budget_feedback(_tables(), 30_000_000)
    assert fb["limit"] == 30_000_000 and fb["total"] == 35_000_000 and fb["over_by"] == 5_000_000
    assert [r["task"] for r in fb["rows"]] == ["An uong", "Thue dia diem", "MC"]
    assert fb["rows"][0] == {"table": "before_event_day", "row_index": 2, "task": "An uong",
                             "cost": 20_000_000, "share_pct": 57}


def test_within_budget_does_not_call_the_reviser():
    reviser = Reviser()
    tables, report = fit_schedule_to_budget(_tables(), "40tr", reviser)
    assert report["status"] == "within_budget" and report["rounds"] == [] and reviser.seen == []


@pytest.mark.parametrize("budget,status", [(None, "no_budget"), ("tuy", "unreadable_budget")])
def test_nothing_to_fit_against(budget, status):
    reviser = Reviser()
    _, report = fit_schedule_to_budget(_tables(), budget, reviser)
    assert report["status"] == status and reviser.seen == []


def test_one_round_brings_it_within_budget():
    reviser = Reviser(_set_food("15000000"))
    tables, report = fit_schedule_to_budget(_tables(), "30tr", reviser)
    assert report["status"] == "within_after_revision"
    assert plan_total(tables) == 30_000_000
    assert len(report["rounds"]) == 1 and report["rounds"][0]["total_after"] == 30_000_000
    assert report["changes"] == [{"table": "before_event_day", "task": "An uong", "old": 20_000_000,
                                  "new": 15_000_000}]
    assert report["budget_check"]["status"] == "within_budget"


def test_rounds_stop_at_the_limit_and_suggest_cuts_without_applying_them():
    reviser = Reviser(_set_food("19000000"), _set_food("18000000"), _set_food("1"))
    tables, report = fit_schedule_to_budget(_tables(), "30tr", reviser, max_rounds=2)
    assert len(reviser.seen) == 2
    assert report["status"] == "over_after_revision"
    assert plan_total(tables) == 33_000_000  # the two accepted rounds, nothing cut in code
    assert reviser.seen[1]["over_by"] == 4_000_000  # round 2 is told the new gap
    assert [s["task"] for s in report["suggestions"]] == ["An uong"]  # largest line covers the 3tr gap
    assert report["message"].isascii() and "3.000.000" in report["message"]


def test_a_round_that_does_not_lower_the_total_is_discarded():
    reviser = Reviser(_set_food("25000000"))
    tables, report = fit_schedule_to_budget(_tables(), "30tr", reviser, max_rounds=1)
    assert plan_total(tables) == 35_000_000
    assert report["rounds"][0]["accepted"] is False


def test_reviser_failure_keeps_the_plan_and_says_why():
    reviser = Reviser(RuntimeError("401 Unauthorized"))
    tables, report = fit_schedule_to_budget(_tables(), "30tr", reviser)
    assert plan_total(tables) == 35_000_000
    assert report["status"] == "over_after_revision"
    assert any("RuntimeError" in p for p in report["problems"])


def test_implausible_price_cuts_are_flagged():
    reviser = Reviser(_set_food("0"))
    _, report = fit_schedule_to_budget(_tables(), "30tr", reviser)
    assert report["status"] == "within_after_revision"
    assert [w["task"] for w in report["price_warnings"]] == ["An uong"]


def test_removed_rows_are_reported():
    reviser = Reviser([{"operation": "delete", "table": "on_event_day", "row_index": 1, "new_values": []}])
    _, report = fit_schedule_to_budget(_tables(), "30tr", reviser)
    assert {"table": "on_event_day", "task": "MC", "old": 5_000_000, "new": None} in report["changes"]


def test_zero_rounds_only_reports():
    reviser = Reviser()
    _, report = fit_schedule_to_budget(_tables(), "30tr", reviser, max_rounds=0)
    assert report["status"] == "over_after_revision" and reviser.seen == [] and report["suggestions"]


# ---------- LLM reviser ----------

class FakeLLM:
    """Stands in for ChatOpenAI and keeps the prompt it was sent."""

    def __init__(self, result):
        self.result, self.prompts = result, []

    def with_structured_output(self, schema, **kw):
        from langchain_core.runnables import RunnableLambda

        def run(prompt_value):
            self.prompts.append(prompt_value.to_string())
            return self.result
        return RunnableLambda(run)


def test_llm_reviser_sends_exact_numbers_and_returns_typed_edits():
    from modules.services.budget_fit import BudgetRevision, RevisionEdit, llm_reviser
    llm = FakeLLM(BudgetRevision(edits=[RevisionEdit(
        operation="update", table="before_event_day", row_index=2,
        new_values=["An uong", "10", "2 tuan truoc", "15000000"], reason="menu re hon")]))
    tables, report = fit_schedule_to_budget(_tables(), "30tr", llm_reviser(llm))
    assert report["status"] == "within_after_revision"
    prompt = llm.prompts[0]
    assert "5.000.000" in prompt and "30.000.000" in prompt and "35.000.000" in prompt
    assert "[2] " in prompt  # rows are numbered so the model can name them


def test_llm_reviser_cannot_insert_rows():
    from pydantic import ValidationError
    from modules.services.budget_fit import RevisionEdit
    with pytest.raises(ValidationError):
        RevisionEdit(operation="insert", table="before_event_day", row_index=-1, new_values=["x"], reason="")


# ---------- /schedule graph ----------

@pytest.fixture
def planner(tmp_path, monkeypatch):
    """The real EventPlanner graph with no network: no embedding index and a scripted model."""
    import sys
    from langchain_core.example_selectors import BaseExampleSelector
    import modules.services.common as common

    class NoExamples(BaseExampleSelector):
        def add_example(self, example):
            return None

        def select_examples(self, input_variables):
            return []

    monkeypatch.setattr(common, "create_example_selector", lambda *a, **k: NoExamples())
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    sys.modules.pop("modules.services.graphs.event_schedule.event_planner", None)
    from conftest import import_graph_module
    return import_graph_module("modules.services.graphs.event_schedule.event_planner").EventPlanner("gpt-4o-mini", 0)


class ScriptedLLM:
    """Answers each structured-output schema with a scripted result, in order."""

    def __init__(self, answers):
        self.answers, self.calls, self.prompts = answers, [], {}

    def with_structured_output(self, schema, **kw):
        from langchain_core.runnables import RunnableLambda

        def run(prompt):
            self.calls.append(schema.__name__)
            self.prompts.setdefault(schema.__name__, []).append(str(prompt))
            return self.answers[schema.__name__].pop(0)
        return RunnableLambda(run)


def test_schedule_graph_runs_the_budget_loop(planner):
    from modules.services.budget_fit import BudgetRevision, RevisionEdit
    from modules.services.schedule_checks import ScheduleFix, ScheduleFixEdit
    from conftest import import_graph_module
    m = import_graph_module("modules.services.graphs.event_schedule.models")
    planner.llm = ScriptedLLM({
        "EventBudget": [m.EventBudget(new_budget=None, original_budget="30tr", currency="VND")],
        "ScheduleTables": [m.ScheduleTables(**_tables())],
        "ScheduleFix": [ScheduleFix(edits=[ScheduleFixEdit(
            operation="insert", table="after_event_day", row_index=-1,
            new_values=["Tra do thue", "1", "1 ngay sau", "0"], reason="empty table")])],
        "BudgetRevision": [BudgetRevision(edits=[RevisionEdit(
            operation="update", table="before_event_day", row_index=2,
            new_values=["An uong", "10", "2 tuan truoc", "15000000"], reason="menu re hon")])],
        "EventSummary": [m.EventSummary(category="Social", command="ok")],
    })
    out = planner.execute_workflow("c1", {"purpose": "tiec", "budget": "30tr"})
    assert planner.llm.calls == ["EventBudget", "ScheduleTables", "ScheduleFix", "BudgetRevision", "EventSummary"]
    assert out["Schedule check"]["status"] == "fixed_after_revision" and out["Schedule check"]["issues"] == []
    assert out["After the event day"][1][0] == "Tra do thue"
    assert out["Budget fit"]["status"] == "within_after_revision"
    assert out["Budget check"]["status"] == "within_budget"
    assert out["Before the event day"][2][3] == "15000000"

    # A user edit afterwards is not revised, and the old fit report is not returned as current.
    from modules.services.graphs.event_schedule.models import ScheduleUpdate, ScheduleUpdateList
    planner.llm = ScriptedLLM({})
    planner.process_update_info = lambda state: {**state, "parsed_table_updates": [ScheduleUpdate(
        operation="update", table="on_event_day", row_index=1, new_values=["MC", "2", "", "9000000"])],
        "edit_problems": []}
    planner.planner_workflow = planner._create_workflow()
    out = planner.execute_workflow("c1", {"Additional information": "MC 9tr"})
    assert out["Budget fit"] is None and out["Budget check"]["status"] == "over_budget"
    assert out["Schedule check"]["status"] == "ok"  # user edits are checked, not revised


def test_schedule_graph_leaves_traces(planner):
    from modules.services.budget_fit import BudgetRevision, RevisionEdit
    from modules.services.schedule_checks import CHECKS, ScheduleFix, ScheduleFixEdit
    from modules.services.trace_store import default_store
    from conftest import import_graph_module
    m = import_graph_module("modules.services.graphs.event_schedule.models")
    planner.llm = ScriptedLLM({
        "EventBudget": [m.EventBudget(new_budget=None, original_budget="30tr", currency="VND")],
        "ScheduleTables": [m.ScheduleTables(**_tables())],
        "ScheduleFix": [ScheduleFix(edits=[ScheduleFixEdit(
            operation="insert", table="after_event_day", row_index=-1,
            new_values=["Tra do thue", "1", "1 ngay sau", "0"], reason="empty table")])],
        "BudgetRevision": [BudgetRevision(edits=[RevisionEdit(
            operation="update", table="before_event_day", row_index=2,
            new_values=["An uong", "10", "2 tuan truoc", "15000000"], reason="r")])],
        "EventSummary": [m.EventSummary(category="Social", command="ok")],
    })
    planner.execute_workflow("conv-t", {"purpose": "tiec", "budget": "30tr"})
    traces = {t["step"]: t for t in default_store().list(workflow="schedule")}
    assert set(traces) == {"budget_advice", "generate", "check_revise", "budget_revise", "summary"}
    assert all(t["subject_id"] == "conv-t" for t in traces.values())
    gen = {c["name"]: c["passed"] for c in traces["generate"]["checks"]}
    # after_event_day is empty; everything else passes; the budget is over.
    assert gen == {**{c: c != "empty_table" for c in CHECKS}, "within_budget": False}


def test_schedule_and_summary_are_told_the_language(planner):
    from modules.services.schedule_checks import ScheduleFix, ScheduleFixEdit
    from conftest import import_graph_module
    m = import_graph_module("modules.services.graphs.event_schedule.models")
    planner.llm = ScriptedLLM({
        "EventBudget": [m.EventBudget(new_budget=None, original_budget="40tr", currency="VND")],
        "ScheduleTables": [m.ScheduleTables(**_tables())],
        "ScheduleFix": [ScheduleFix(edits=[ScheduleFixEdit(
            operation="insert", table="after_event_day", row_index=-1,
            new_values=["Tra do thue", "1", "1 ngay sau", "0"], reason="empty table")])],
        "BudgetRevision": [],
        "EventSummary": [m.EventSummary(category="Corporate", command="ok")],
    })
    planner.execute_workflow("lang", {"purpose": "tat nien cong ty", "guests": "40", "budget": "40tr"})
    assert "in Vietnamese" in planner.llm.prompts["ScheduleTables"][0]
    assert "in Vietnamese" in planner.llm.prompts["EventSummary"][0]
    # No sign either way: no line is added and the prompt's own "same language" rule applies.
    planner.llm.answers = {"EventBudget": [m.EventBudget(new_budget=None, original_budget="40tr", currency="VND")],
                           "ScheduleTables": [m.ScheduleTables(**_tables())],
                           "ScheduleFix": [ScheduleFix(edits=[ScheduleFixEdit(
                               operation="insert", table="after_event_day", row_index=-1,
                               new_values=["x", "1", "1 day after", "0"], reason="empty table")])],
                           "EventSummary": [m.EventSummary(category="Social", command="ok")]}
    planner.execute_workflow("lang2", {"guests": "40", "budget": "40tr"})
    assert "Write every task name" not in planner.llm.prompts["ScheduleTables"][1]


# ---------- far under budget ----------
# gemma4 planned 1,150 USD of a 15,000 USD offsite, most tasks at 0, and it passed as within_budget.

def _with_unpriced():
    t = _tables()
    t["before_event_day"].insert(3, ["Trang tri", "6", "2 tuan truoc", "0"])
    return t


def test_far_under_budget_is_flagged_without_changing_the_status():
    from modules.services.schedule_ops import budget_check
    check = budget_check("200tr", _with_unpriced())  # 35tr of 200tr = 18%
    assert check["status"] == "within_budget"  # callers that read status keep working
    assert check["warning"] == "far_under_budget" and check["used_pct"] == 18 and check["unpriced_tasks"] == 1
    assert "18%" in check["note"] and check["note"].isascii()
    assert budget_check("100tr", _tables())["warning"] is None  # 35% is a lean plan, not a missing one
    assert budget_check("30tr", _tables())["warning"] is None  # over budget has its own loop


def test_threshold_comes_from_env(monkeypatch):
    from modules.services.schedule_ops import budget_check
    monkeypatch.setenv("PLANZ_UNDER_BUDGET_SHARE", "0.5")
    assert budget_check("100tr", _tables())["warning"] == "far_under_budget"
    monkeypatch.setenv("PLANZ_UNDER_BUDGET_SHARE", "abc")
    assert budget_check("100tr", _tables())["warning"] is None  # bad value: default 0.3, logged


def _price_decor(amount):
    return [{"operation": "update", "table": "before_event_day", "row_index": 3,
             "new_values": ["Trang tri", "6", "2 tuan truoc", amount]}]


def test_one_pricing_round_fills_unpriced_tasks():
    pricer = Reviser(_price_decor("40000000"))
    tables, report = fit_schedule_to_budget(_with_unpriced(), "200tr", Reviser(), price_missing=pricer)
    assert len(pricer.seen) == 1
    fb = pricer.seen[0]
    assert fb["limit"] == 200_000_000 and fb["total"] == 35_000_000 and fb["room"] == 165_000_000
    assert [r["task"] for r in fb["unpriced"]] == ["Trang tri"]
    assert report["status"] == "priced_after_revision" and plan_total(tables) == 75_000_000
    assert report["changes"] == [{"table": "before_event_day", "task": "Trang tri", "old": 0, "new": 40_000_000}]
    assert report["budget_check"]["status"] == "within_budget"


@pytest.mark.parametrize("edits,why", [
    (_price_decor("190000000"), "over"),  # pushes the plan over budget
    ([{"operation": "update", "table": "before_event_day", "row_index": 1,
       "new_values": ["Thue dia diem", "8", "4 tuan truoc", "1000000"]}], "lowered"),  # pricing may only raise
    ([], "no change"),
])
def test_a_bad_pricing_round_is_discarded(edits, why):
    tables, report = fit_schedule_to_budget(_with_unpriced(), "200tr", Reviser(), price_missing=Reviser(edits))
    assert plan_total(tables) == 35_000_000, why
    assert report["status"] == "within_budget" and report["budget_check"]["warning"] == "far_under_budget"
    assert report["rounds"][0]["accepted"] is False and report["problems"]


def test_pricing_failure_keeps_the_plan():
    tables, report = fit_schedule_to_budget(_with_unpriced(), "200tr", Reviser(),
                                            price_missing=Reviser(RuntimeError("timeout")))
    assert plan_total(tables) == 35_000_000 and "timeout" in report["problems"][0]


def test_without_a_pricer_the_warning_is_still_reported():
    _, report = fit_schedule_to_budget(_with_unpriced(), "200tr", Reviser())
    assert report["status"] == "within_budget" and report["rounds"] == []
    assert report["budget_check"]["warning"] == "far_under_budget" and "18%" in report["message"]


def test_schedule_graph_prices_a_plan_far_under_budget(planner):
    from modules.services.budget_fit import BudgetPricing, PricingEdit
    from modules.services.schedule_checks import ScheduleFix, ScheduleFixEdit
    from conftest import import_graph_module
    m = import_graph_module("modules.services.graphs.event_schedule.models")
    planner.llm = ScriptedLLM({
        "EventBudget": [m.EventBudget(new_budget=None, original_budget="200tr", currency="VND")],
        "ScheduleTables": [m.ScheduleTables(**_tables())],
        "ScheduleFix": [ScheduleFix(edits=[ScheduleFixEdit(
            operation="insert", table="after_event_day", row_index=-1,
            new_values=["Tra do thue", "1", "1 ngay sau", "0"], reason="empty table")])],
        "BudgetPricing": [BudgetPricing(edits=[PricingEdit(
            table="on_event_day", row_index=1, new_values=["MC", "2", "", "15000000"], reason="gia MC")])],
        "EventSummary": [m.EventSummary(category="Social", command="ok")],
    })
    out = planner.execute_workflow("under", {"purpose": "tiec", "budget": "200tr"})
    assert planner.llm.calls == ["EventBudget", "ScheduleTables", "ScheduleFix", "BudgetPricing", "EventSummary"]
    assert out["Budget fit"]["status"] == "priced_after_revision"
    assert out["On the event day"][1][3] == "15000000"
    assert out["Budget check"]["warning"] == "far_under_budget"  # 45tr of 200tr: still flagged, and said so
    assert any("22%" in n for n in out["Notes"])


# ---------- language of the check messages ----------

def test_budget_note_follows_the_plan_language():
    # A Vietnamese plan once carried "Planned total is within the budget" into its summary.
    from modules.services.schedule_ops import budget_check
    vi, en = budget_check("100tr", _tables(), "vi"), budget_check("100tr", _tables(), "en")
    assert vi["note"].startswith("T\u1ed5ng d\u1ef1 ki\u1ebfn n\u1eb1m trong ng\u00e2n s\u00e1ch")
    assert en["note"].startswith("Planned total is within the budget")
    assert budget_check("100tr", _tables())["note"] == en["note"]  # unknown language keeps the old English
    assert "v\u01b0\u1ee3t ng\u00e2n s\u00e1ch" in budget_check("30tr", _tables(), "vi")["note"]
    assert "m\u1ed7i m\u00e2m" in budget_check("1tr5 moi mam", _tables(), "vi")["note"]
    far = budget_check("200tr", _with_unpriced(), "vi")["note"]
    assert "18%" in far and "1 vi\u1ec7c ch\u01b0a c\u00f3 gi\u00e1" in far


def test_fit_messages_follow_the_plan_language():
    over = _tables()
    _, vi = fit_schedule_to_budget(over, "30tr", lambda t, f: [], max_rounds=1, lang="vi")
    _, en = fit_schedule_to_budget(over, "30tr", lambda t, f: [], max_rounds=1, lang="en")
    _, old = fit_schedule_to_budget(over, "30tr", lambda t, f: [], max_rounds=1)
    assert vi["message"].startswith("V\u1eabn v\u01b0\u1ee3t ng\u00e2n s\u00e1ch")
    assert en["message"].startswith("Still over the budget")
    assert old["message"].startswith("Van vuot ngan sach") and old["message"].isascii()


def test_an_unknown_language_falls_back_and_says_so(caplog):
    from modules.services.check_messages import say
    assert say("schedule_ok", "fr", "vi_ascii") == "Lich da qua kiem tra."
    assert "No 'fr' text" in caplog.text
