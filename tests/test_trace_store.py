"""Trace store: one row per model step, with checks and what the user did with the result.

Written before the code (test-first). Traces feed the weekly error analysis: sample unreviewed rows,
name the failure type, count types, turn the common ones into failure-set cases and checks.
"""
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import import_skipping_init
from modules.services.trace_store import TraceStore, prompt_version, traced

TODAY = date(2026, 12, 2)


@pytest.fixture
def store(tmp_path):
    return TraceStore(str(tmp_path / "traces.sqlite"))


def test_record_and_read_back(store):
    tid = store.record("schedule", "generate", input={"text": "dam cuoi 300 khach"}, output={"rows": 12},
                       checks=[{"name": "deadlines_parse", "passed": True}], model="gpt-4o-mini",
                       prompt_version="abc123", subject_id="conv-1", latency_ms=850)
    t = store.get(tid)
    assert t["workflow"] == "schedule" and t["step"] == "generate" and t["status"] == "ok"
    assert t["input"] == {"text": "dam cuoi 300 khach"} and t["output"] == {"rows": 12}
    assert t["checks"][0]["name"] == "deadlines_parse" and t["subject_id"] == "conv-1"
    assert t["outcome"] is None and t["failure_type"] is None


def test_failed_check_sets_status(store):
    tid = store.record("schedule", "generate", input={}, checks=[{"name": "deadlines_parse", "passed": False,
                                                                  "detail": "row 3: 'som'"}])
    assert store.get(tid)["status"] == "check_failed"


def test_secrets_are_redacted_and_big_fields_cut(store):
    tid = store.record("chat", "answer", input={"key": "sk-proj-ABCdef_123456"}, output="x" * 50_000)
    t = store.get(tid)
    assert "sk-proj" not in str(t["input"]) and "sk-***" in str(t["input"])
    assert len(t["output"]) < 25_000 and t["output"].endswith("[cut]")


def test_outcome_and_review(store):
    tid = store.record("command_bar", "llm", input={"text": "coc xe 1tr5"})
    store.set_outcome(tid, "rejected", note="wrong line")
    store.review(tid, failure_type="Wrong money line ", note="matched xe cuoi instead of xe dua don")
    t = store.get(tid)
    assert t["outcome"] == "rejected" and t["outcome_note"] == "wrong line"
    assert t["failure_type"] == "wrong money line" and t["reviewed_at"]
    with pytest.raises(ValueError):
        store.set_outcome(tid, "maybe")


def test_list_sample_and_failure_counts(store):
    ids = [store.record("questions", "llm", input={"q": i}) for i in range(6)]
    store.record("schedule", "generate", input={})
    store.review(ids[0], failure_type="made up amount")
    store.review(ids[1], failure_type="made up amount")
    store.review(ids[2], failure_type="ok")
    assert len(store.list(workflow="questions")) == 6
    assert len(store.list(workflow="questions", reviewed=False)) == 3
    sample = store.sample(10, workflow="questions")
    assert {t["id"] for t in sample} == set(ids[3:])  # only unreviewed rows are sampled
    assert store.failure_counts() == [{"failure_type": "made up amount", "count": 2}]  # "ok" is not a failure


def test_disabled_store_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_TRACES", "off")
    off = TraceStore(str(tmp_path / "t.sqlite"))
    assert off.record("x", "y", input={}) is None and off.list() == []


def test_unusable_path_falls_back_to_disabled(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("not a dir")
    broken = TraceStore(str(blocker / "traces.sqlite"))
    assert broken.enabled is False and broken.disabled_reason
    assert broken.record("x", "y", input={}) is None


def test_traced_records_latency_checks_and_errors(store):
    with traced("questions", "llm", {"q": "con bao nhieu"}, store=store, model="m", subject_id="e1") as span:
        span.output = {"answer": "con 5tr"}
        span.check("amount_matches_data", False, "said 5tr, data says 4tr")
    t = store.get(span.id)
    assert t["status"] == "check_failed" and t["latency_ms"] is not None and t["model"] == "m"

    with pytest.raises(RuntimeError):
        with traced("questions", "llm", {"q": "?"}, store=store) as span:
            raise RuntimeError("401 Unauthorized")
    t = store.get(span.id)
    assert t["status"] == "error" and "RuntimeError" in t["error"]


def test_prompt_version_changes_with_text():
    assert prompt_version("a") == prompt_version("a") != prompt_version("b")
    assert len(prompt_version("a")) == 10


# ---------- wiring ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    import sys
    for name in ("modules.routers.plan_router", "modules.routers.trace_router"):
        sys.modules.pop(name, None)
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router)
    app.include_router(import_skipping_init("modules.routers.trace_router", "modules.routers").trace_router)
    return TestClient(app)


def _event(client):
    return client.post("/events", json={"template_id": "wedding_north", "date": "2027-04-18", "guests": 250,
                                        "budget": "300tr"}).json()["event"]


def test_command_outcomes_reach_the_trace(client):
    event = _event(client)
    first = client.post(f"/events/{event['id']}/commands", json={"text": "xong dat nha hang"}).json()
    tid = first["trace_id"]
    pid = first["options"][0]["proposal_id"]
    assert client.post(f"/events/{event['id']}/proposals/{pid}/confirm", json={}).status_code == 200
    t = client.get(f"/traces/{tid}").json()["data"]
    assert t["workflow"] == "command_bar" and t["step"] == "rules" and t["outcome"] == "confirmed"

    second = client.post(f"/events/{event['id']}/commands", json={"text": "xong in thiep"}).json()
    client.post(f"/events/{event['id']}/proposals/{second['options'][0]['proposal_id']}/reject")
    assert client.get(f"/traces/{second['trace_id']}").json()["data"]["outcome"] == "rejected"


def test_questions_are_traced(client):
    event = _event(client)
    r = client.post(f"/events/{event['id']}/ask", json={"question": "con bao nhieu tien?"}).json()["data"]
    t = client.get(f"/traces/{r['trace_id']}").json()["data"]
    assert t["workflow"] == "questions" and t["step"] == "typed_query"


def test_review_endpoints(client):
    event = _event(client)
    tid = client.post(f"/events/{event['id']}/commands", json={"text": "xong dat nha hang"}).json()["trace_id"]
    assert [t["id"] for t in client.get("/traces/sample", params={"n": 5}).json()["data"]] == [tid]
    r = client.post(f"/traces/{tid}/review", json={"failure_type": "picked wrong task", "note": "n"})
    assert r.status_code == 200
    assert client.get("/traces/failure-types").json()["data"] == [{"failure_type": "picked wrong task", "count": 1}]
    assert client.get("/traces", params={"workflow": "command_bar"}).json()["data"][0]["id"] == tid
    assert client.get("/traces/999999").status_code == 404


def test_review_endpoints_are_off_by_default(client, monkeypatch):
    monkeypatch.delenv("PLANZ_TRACE_ADMIN")
    assert client.get("/traces").status_code == 404


def test_budget_rounds_are_traced(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    from modules.services.budget_fit import fit_schedule_to_budget
    from modules.services.schedule_ops import DEFAULT_HEADER
    tables = {"before_event_day": [list(DEFAULT_HEADER), ["An uong", "10", "2 tuan truoc", "40000000"],
                                   ["Total", "0", "", "0"]]}

    def revise(t, feedback):
        return [{"operation": "update", "table": "before_event_day", "row_index": 1,
                 "new_values": ["An uong", "10", "2 tuan truoc", "30000000"]}]
    _, report = fit_schedule_to_budget(tables, "30tr", revise, trace_subject="conv-9")
    t = TraceStore().get(report["rounds"][0]["trace_id"])
    assert t["workflow"] == "schedule" and t["step"] == "budget_revise" and t["subject_id"] == "conv-9"
    assert {c["name"]: c["passed"] for c in t["checks"]} == {"lowered_total": True, "within_budget": True}


def test_intake_steps_are_traced(tmp_path, monkeypatch):
    import sys
    from langchain_core.example_selectors import BaseExampleSelector
    from langchain_core.runnables import RunnableLambda
    import modules.services.common as common
    from conftest import import_graph_module

    class NoExamples(BaseExampleSelector):
        def add_example(self, example):
            return None

        def select_examples(self, input_variables):
            return []

    class Scripted:
        def __init__(self, answers):
            self.answers = answers

        def with_structured_output(self, schema, **kw):
            return RunnableLambda(lambda _: self.answers[schema.__name__])

    monkeypatch.setattr(common, "create_example_selector", lambda *a, **k: NoExamples())
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    sys.modules.pop("modules.services.graphs.event_suggestion.event_suggester", None)
    mod = import_graph_module("modules.services.graphs.event_suggestion.event_suggester")
    models = import_graph_module("modules.services.graphs.event_suggestion.models")
    suggester = mod.EventSuggester("gpt-4o-mini", 0)
    suggester.llm = Scripted({
        "QueryType": models.QueryType(category="EVENT_RELATED", language="Vietnamese"),
        "EventDetails": models.EventDetails(purpose=None, guests="300", budget=None, deadline=None, duration=None,
                                            location=None, theme=None, activities=None)})
    state = models.PlannerState(user_input="300 khach", conversation_id="c-try")
    state = suggester.classify_query(state)
    state = suggester.extract_event_details(state)

    traces = {t["step"]: t for t in TraceStore().list(workflow="intake")}
    assert set(traces) == {"classify", "extract"}
    assert traces["extract"]["subject_id"] == "c-try"
    assert {c["name"]: c["passed"] for c in traces["extract"]["checks"]} == {"has_purpose": False}
