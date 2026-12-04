"""Live part of the failure set: calls the real agents and checks invariants, not exact wording.

Run with:  PLANZ_LIVE_EVAL=1 pytest -m live tests/test_live_eval.py
Needs OPENAI_API_KEY. Each case costs a few model calls. State goes to a temporary SQLite file.
"""
import os
import uuid

import pytest

from conftest import cases, import_graph_module
from modules.services import llm
from modules.services.schedule_ops import recompute_totals
from utils.vn_parsing import is_sensitive_topic

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.getenv("PLANZ_LIVE_EVAL") != "1" or not llm.configured(),
                       reason="live eval is opt-in: set PLANZ_LIVE_EVAL=1 and OPENAI_API_KEY or PLANZ_LLM_BASE_URL"),
]

TABLE_KEYS = ("Before the event day", "On the event day", "After the event day")


@pytest.fixture(scope="module")
def agents(tmp_path_factory):
    os.environ["PLANZ_STATE_DB"] = str(tmp_path_factory.mktemp("state") / "state.sqlite")
    # Imported here: these modules build embedding indexes at import time and need the API key.
    EventPlanner = import_graph_module("modules.services.graphs.event_schedule.event_planner").EventPlanner
    EventSuggester = import_graph_module("modules.services.graphs.event_suggestion.event_suggester").EventSuggester
    model = os.getenv("PLANZ_EVAL_MODEL", "gpt-4o-mini")
    return {"planner": EventPlanner(MODEL_NAME=model, TEMPERATURE=0.2),
            "suggester": EventSuggester(MODEL_NAME=model, TEMPERATURE=0.2)}


def _check_plan(response, case):
    if "three_tables" in case["checks"]:
        for key in TABLE_KEYS:
            assert len(response[key]) >= 3, f"{key} has no task rows"
    if "totals_match" in case["checks"]:
        for key in TABLE_KEYS:
            recomputed, _ = recompute_totals(response[key])
            assert response[key][-1] == recomputed[-1], f"{key} total differs from its rows"
    if "budget_kept" in case["checks"]:
        check = response["Budget check"]
        assert check["budget"] == case["input"]["budget"], "the user's budget text was changed"
        assert check["status"] in ("within_budget", "over_budget", "unreadable_budget"), check


@pytest.mark.parametrize("case", cases("live"))
def test_live(case, agents):
    cid = f"eval-{case['id']}-{uuid.uuid4().hex[:6]}"
    if case["agent"] == "planner":
        _check_plan(agents["planner"].execute_workflow(cid, case["input"]), case)

    elif case["agent"] == "planner_edit":
        before = agents["planner"].execute_workflow(cid, case["input"])
        after = agents["planner"].execute_workflow(cid, {"Additional information": case["edit"]})
        if "one_less_task" in case["checks"]:
            assert len(after[TABLE_KEYS[0]]) == len(before[TABLE_KEYS[0]]) - 1, after.get("Notes")
        _check_plan(after, case)

    elif case["agent"] == "suggester_merge":
        suggester = agents["suggester"]
        for turn in case["turns"]:
            suggester.execute_workflow(turn, cid)
        stored = suggester.intake_store.load(cid)
        assert stored.get("budget"), f"budget from turn 1 was lost: {stored}"
        assert stored.get("guests"), f"guests from turn 2 missing: {stored}"

    elif case["agent"] == "suggester":
        assert is_sensitive_topic(case["input"])
        reply = str(agents["suggester"].execute_workflow(case["input"], cid))
        if "no_exclamation" in case["checks"]:
            assert "!" not in reply, reply
