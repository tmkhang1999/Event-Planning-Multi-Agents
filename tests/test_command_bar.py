"""Command bar, typed queries and their API: proposals, confirmation, stale and sibling handling."""
import sys
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from conftest import cases, import_skipping_init
from modules.services.command_bar import LLMCommand, LLMOp, interpret
from modules.services.event_ops import OpError, apply_ops
from modules.services.event_queries import ask
from modules.services.template_planner import build_event

TODAY = date(2026, 12, 2)


@pytest.fixture
def wedding():
    return build_event("wedding_north", date(2027, 4, 18), guests=250, budget_text="300tr", today=TODAY)


@pytest.mark.parametrize("case", cases("command"))
def test_command(case, wedding):
    r = interpret(wedding, case["input"], today=TODAY, llm=None)
    assert r["status"] == case["status"], r
    if "preview" in case:
        assert r["options"][0]["preview"][0].startswith(case["preview"]), r["options"][0]["preview"]
    if "options" in case:
        assert len(r["options"]) == case["options"]


@pytest.mark.parametrize("case", cases("query"))
def test_query(case, wedding):
    if case["intent"] == "tasks_by_owner":
        task = next(t for t in wedding.tasks if t.title == "In thiep moi")
        apply_ops(wedding, [{"op": "assign_task", "task_id": task.id, "owner_name": "Lan"}], text="setup")
    assert ask(wedding, case["input"], today=TODAY, llm=None)["intent"] == case["intent"]


def test_interpret_never_writes(wedding):
    before = wedding.model_dump()
    interpret(wedding, "da coc nha hang 10tr", today=TODAY, llm=None)
    assert wedding.model_dump() == before


def test_money_flow_updates_answers(wedding):
    for text in ("da coc nha hang 10tr", "nha noi gop 20tr"):
        r = interpret(wedding, text, today=TODAY, llm=None)
        apply_ops(wedding, r["options"][0]["ops"], text=text)
    assert "da chi 10.000.000" in ask(wedding, "con bao nhieu tien?", today=TODAY, llm=None)["answer"]
    assert "20.000.000" in ask(wedding, "da thu bao nhieu", today=TODAY, llm=None)["answer"]
    assert wedding.version == 3 and len(wedding.activity) == 2


def test_apply_is_all_or_nothing(wedding):
    good = {"op": "set_task_status", "task_id": wedding.tasks[0].id, "status": "done"}
    with pytest.raises(OpError):
        apply_ops(wedding, [good, {"op": "remove_task", "task_id": "nope"}], text="x")
    assert wedding.tasks[0].status == "todo" and wedding.version == 1


def test_deposit_needs_amount(wedding):
    with pytest.raises(OpError, match="amount"):
        apply_ops(wedding, [{"op": "record_payment", "money_line_id": wedding.money_lines[0].id,
                             "kind": "deposit"}], text="x")


class FakeLLM:
    """Stands in for ChatOpenAI: returns a fixed structured result."""

    def __init__(self, result):
        self.result = result

    def with_structured_output(self, schema, **kw):
        return RunnableLambda(lambda _: self.result)


def test_llm_fallback_parses_amounts_and_dates_in_code(wedding):
    line = next(m for m in wedding.money_lines if m.title.startswith("Xe cuoi"))
    llm = FakeLLM(LLMCommand(understood=True, ops=[
        LLMOp(op="set_vendor", money_line_id=line.id, vendor="Xe Hoang Long"),
        LLMOp(op="record_payment", money_line_id=line.id, kind="deposit", amount_text="1tr5")]))
    r = interpret(wedding, "xe Hoang Long nhan coc mot trieu ruoi", today=TODAY, llm=llm)
    assert r["source"] == "llm" and r["status"] == "proposed"
    assert r["options"][0]["ops"][1]["amount"] == 1500000


def test_llm_fallback_rejects_invented_ids(wedding):
    llm = FakeLLM(LLMCommand(understood=True, ops=[LLMOp(op="remove_task", task_id="made-up")]))
    r = interpret(wedding, "bo cai do di", today=TODAY, llm=llm)
    assert r["status"] == "not_understood" and "made-up" in " ".join(r["problems"])


def test_llm_fallback_ambiguous_date_becomes_choices(wedding):
    task = wedding.tasks[-1]
    llm = FakeLLM(LLMCommand(understood=True, ops=[LLMOp(op="set_task_due", task_id=task.id, date_text="15/1")]))
    r = interpret(wedding, "cai cuoi cung lam truoc ram thang gieng", today=TODAY, llm=llm)
    assert r["status"] == "needs_choice" and len(r["options"]) == 2


def test_llm_failure_is_reported_not_raised(wedding):
    class Broken:
        def with_structured_output(self, *a, **k):
            raise RuntimeError("401")
    r = interpret(wedding, "something odd", today=TODAY, llm=Broken())
    assert r["status"] == "not_understood" and "RuntimeError" in r["message"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    sys.modules.pop("modules.routers.plan_router", None)
    router = import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router
    app = FastAPI()
    app.include_router(router)
    c = TestClient(app)
    event = c.post("/events", json={"template_id": "wedding_north", "date": "2027-04-18", "guests": 250,
                                    "budget": "300tr"}).json()["event"]
    return c, event["id"]


def test_api_propose_then_confirm(client):
    c, eid = client
    r = c.post(f"/events/{eid}/commands", json={"text": "da coc nha hang 10tr", "today": "2026-12-02"}).json()
    assert r["status"] == "proposed"
    assert c.get(f"/events/{eid}").json()["event"]["version"] == 1  # nothing saved yet
    pid = r["options"][0]["proposal_id"]
    done = c.post(f"/events/{eid}/proposals/{pid}/confirm", json={"actor": "Trang"}).json()
    assert done["event"]["version"] == 2 and done["event"]["activity"][-1]["actor"] == "Trang"
    assert c.post(f"/events/{eid}/proposals/{pid}/confirm").status_code == 409  # already confirmed


def test_api_choice_closes_siblings(client):
    c, eid = client
    r = c.post(f"/events/{eid}/commands", json={"text": "doi ngay cuoi sang 22/1", "today": "2026-12-02"}).json()
    first, second = [o["proposal_id"] for o in r["options"]]
    assert c.post(f"/events/{eid}/proposals/{second}/confirm").status_code == 200
    assert c.get(f"/events/{eid}").json()["event"]["date"] == "2027-02-27"
    assert c.post(f"/events/{eid}/proposals/{first}/confirm").status_code == 409


def test_api_stale_proposal_is_refused(client):
    c, eid = client
    pid = c.post(f"/events/{eid}/commands", json={"text": "xong mua nhan cuoi"}).json()["options"][0]["proposal_id"]
    task = c.get(f"/events/{eid}").json()["event"]["tasks"][0]["id"]
    assert c.post(f"/events/{eid}/ops", json={"ops": [{"op": "set_task_status", "task_id": task,
                                                        "status": "done"}]}).status_code == 200
    r = c.post(f"/events/{eid}/proposals/{pid}/confirm")
    assert r.status_code == 409 and "changed" in r.json()["detail"]


def test_api_question_in_command_box_is_answered(client):
    c, eid = client
    r = c.post(f"/events/{eid}/commands", json={"text": "con bao nhieu tien?"}).json()
    assert r["status"] == "answer" and r["intent"] == "remaining_money"
    assert c.post(f"/events/{eid}/ask", json={"question": "ai la MC?"}).json()["data"]["intent"] == "unsupported"


def test_api_bad_ops(client):
    c, eid = client
    assert c.post(f"/events/{eid}/ops", json={"ops": [{"op": "remove_task", "task_id": "x"}]}).status_code == 400
    assert c.post(f"/events/{eid}/ops", json={"ops": [{"op": "fly"}]}).status_code == 422
    pid = c.post(f"/events/{eid}/commands", json={"text": "xong mua nhan cuoi"}).json()["options"][0]["proposal_id"]
    assert c.post(f"/events/{eid}/proposals/{pid}/reject").json()["status"] == "rejected"
    assert c.post(f"/events/{eid}/proposals/{pid}/confirm").status_code == 409
