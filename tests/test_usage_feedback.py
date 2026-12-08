"""Token usage and cost on traces, trace retention, and feedback on chat answers."""
import logging
import sqlite3
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

import api_fakes
from conftest import import_skipping_init
from fake_openai_server import FakeOpenAIServer
from modules.services import auth, limits, llm
from modules.services.trace_store import (FeedbackStore, TraceStore, current_span, default_store, retention_days,
                                          traced)

# The fake server answers every chat call with 1 prompt token and 1 completion token.
PRICES = "gpt-6-luna=1000000/2000000,gemma4:12b=0/0"  # so one call costs 1 + 2 = 3 USD


class Verdict(BaseModel):
    kind: str
    sure: bool


@pytest.fixture
def server(monkeypatch):
    fake = FakeOpenAIServer(lambda body: {"content": '{"kind": "plan", "sure": true}'})
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", fake.url)
    for name in ("PLANZ_LLM_MODEL", "PLANZ_LLM_FALLBACK_BASE_URL", "PLANZ_LLM_MODEL_MAIN", "PLANZ_LLM_MODEL_FAST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PLANZ_LLM_PRICES", PRICES)
    llm.reset_fallback()
    yield fake
    llm.reset_fallback()
    fake.close()


def _only_trace(workflow="t"):
    rows = default_store().list(workflow=workflow)
    assert len(rows) == 1
    return rows[0]


# ---------- prices ----------

def test_prices_are_read_per_model_and_a_dated_name_uses_its_family(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_PRICES", "gpt-4o=2.5/10, gpt-4o-mini=0.15/0.60 ,gemma4:12b=0/0")
    assert llm.estimate_cost("gpt-4o-mini", 1_000_000, 1_000_000) == pytest.approx(0.75)
    assert llm.estimate_cost("gpt-4o-mini-2024-07-18", 2_000_000, 0) == pytest.approx(0.30)  # longest prefix wins
    assert llm.estimate_cost("GPT-4o", 0, 1_000_000) == pytest.approx(10)
    assert llm.estimate_cost("gemma4:12b", 5000, 5000) == 0
    assert llm.estimate_cost("some-other-model", 1000, 1000) is None


def test_no_prices_means_no_cost_and_a_bad_entry_is_ignored_with_a_reason(monkeypatch, caplog):
    monkeypatch.delenv("PLANZ_LLM_PRICES", raising=False)
    assert llm.estimate_cost("gpt-6-luna", 1000, 1000) is None
    with caplog.at_level(logging.ERROR, logger="modules.services.llm"):
        monkeypatch.setenv("PLANZ_LLM_PRICES", "gpt-6-luna=cheap,gpt-4o-mini=0.15/0.60,=1/2,x=-1/2")
        assert llm.estimate_cost("gpt-6-luna", 1000, 1000) is None
        assert llm.estimate_cost("gpt-4o-mini", 1_000_000, 0) == pytest.approx(0.15)
    assert "gpt-6-luna=cheap" in caplog.text and "model=input/output" in caplog.text


# ---------- usage reaches the span ----------

def test_a_model_call_inside_a_span_is_saved_with_tokens_and_cost(server):
    model = llm.chat_model("gpt-6-luna")
    with traced("t", "one_call", {"q": "x"}) as span:
        model.invoke("hello")
        assert span.usage == {"llm_calls": 1, "prompt_tokens": 1, "completion_tokens": 1, "cost_usd": 3.0}
    row = _only_trace()
    assert (row["llm_calls"], row["prompt_tokens"], row["completion_tokens"], row["cost_usd"]) == (1, 1, 1, 3.0)


def test_structured_calls_and_several_calls_add_up(server):
    model = llm.chat_model("gpt-6-luna")
    with traced("t", "three_calls", {"q": "x"}):
        assert model.with_structured_output(Verdict).invoke("classify").kind == "plan"
        model.invoke("a")
        model.invoke("b")
    row = _only_trace()
    assert (row["llm_calls"], row["prompt_tokens"], row["completion_tokens"], row["cost_usd"]) == (3, 3, 3, 9.0)


def test_a_model_without_a_price_is_counted_but_not_costed(server):
    with traced("t", "unpriced", {}):
        llm.chat_model("gpt-6-luna").invoke("a")
        llm.chat_model("mystery-model").invoke("b")
    row = _only_trace()
    assert (row["llm_calls"], row["prompt_tokens"]) == (2, 2)
    assert row["cost_usd"] is None  # a partial sum would read as the whole cost


def test_a_call_outside_any_span_and_a_span_without_calls_are_fine(server):
    assert current_span() is None
    assert llm.chat_model("gpt-6-luna").invoke("hello").content
    with traced("t", "no_call", {}) as span:
        assert current_span() is span
    assert current_span() is None
    row = _only_trace()
    assert row["llm_calls"] is None and row["prompt_tokens"] is None and row["cost_usd"] is None


def test_an_inner_span_takes_its_own_calls(server):
    model = llm.chat_model("gpt-6-luna")
    with traced("t", "outer", {}) as outer:
        model.invoke("a")
        with traced("t", "inner", {}) as inner:
            model.invoke("b")
            model.invoke("c")
        assert current_span() is outer
    assert outer.usage["llm_calls"] == 1 and inner.usage["llm_calls"] == 2


def test_a_failed_step_keeps_the_usage_of_the_calls_it_made(server):
    with pytest.raises(RuntimeError):
        with traced("t", "fails", {}):
            llm.chat_model("gpt-6-luna").invoke("a")
            raise RuntimeError("check failed after the call")
    row = _only_trace()
    assert row["status"] == "error" and row["llm_calls"] == 1 and row["cost_usd"] == 3.0
    assert current_span() is None


def test_the_fallback_models_tokens_are_counted_once_at_its_own_price(server, monkeypatch):
    local = FakeOpenAIServer(lambda body: {"content": "from the local model"})
    server.reply = lambda body: {"status": 401, "error": {"code": "invalid_api_key", "message": "bad key"}}
    monkeypatch.setenv("PLANZ_LLM_FALLBACK_BASE_URL", local.url)
    monkeypatch.setenv("PLANZ_LLM_FALLBACK_MODEL", "gemma4:12b")
    try:
        with traced("t", "fallback", {}):
            assert llm.chat_model("gpt-6-luna").invoke("hello").content == "from the local model"
        row = _only_trace()
        assert (row["llm_calls"], row["prompt_tokens"], row["completion_tokens"], row["cost_usd"]) == (1, 1, 1, 0.0)
    finally:
        local.close()


def test_callbacks_the_caller_passes_are_kept(server):
    from langchain_core.callbacks import BaseCallbackHandler

    class Seen(BaseCallbackHandler):
        ended = 0

        def on_llm_end(self, response, **kwargs):
            Seen.ended += 1

    with traced("t", "own_callback", {}) as span:
        llm.chat_model("gpt-6-luna", callbacks=[Seen()]).invoke("hello")
    assert Seen.ended == 1 and span.usage["llm_calls"] == 1


def test_a_broken_usage_reading_does_not_break_the_call(server, monkeypatch, caplog):
    monkeypatch.setattr(llm, "_read_usage", lambda response: 1 / 0)
    with caplog.at_level(logging.ERROR, logger="modules.services.llm"):
        with traced("t", "broken_reader", {}):
            assert llm.chat_model("gpt-6-luna").invoke("hello").content
    assert "Token usage not recorded" in caplog.text


# ---------- the traces table ----------

def test_a_db_made_before_the_usage_columns_gets_them(tmp_path):
    path = str(tmp_path / "old.sqlite")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE traces (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,"
                 " workflow TEXT NOT NULL, step TEXT NOT NULL, status TEXT NOT NULL, model TEXT, prompt_version TEXT,"
                 " subject_id TEXT, latency_ms INTEGER, input TEXT, output TEXT, checks TEXT, error TEXT, outcome TEXT,"
                 " outcome_note TEXT, outcome_at TEXT, failure_type TEXT, review_note TEXT, reviewed_at TEXT)")
    conn.execute("INSERT INTO traces (workflow, step, status, input) VALUES ('chat', 'answer', 'ok', ?)", ('"old"',))
    conn.commit()
    conn.close()
    store = TraceStore(path)
    assert store.enabled
    old = store.list()[0]
    assert old["input"] == "old" and old["prompt_tokens"] is None
    new_id = store.record("chat", "answer", input="new", usage={"prompt_tokens": 10, "completion_tokens": 2,
                                                                 "llm_calls": 1, "cost_usd": 0.001})
    assert store.get(new_id)["prompt_tokens"] == 10
    assert TraceStore(path).enabled  # opening it again adds nothing twice


def _age(store, trace_id, days):
    with store._conn:
        store._conn.execute("UPDATE traces SET created_at = datetime('now', ?) WHERE id = ?",
                            (f"-{days} days", trace_id))


def test_prune_deletes_only_traces_older_than_the_limit(tmp_path):
    store = TraceStore(str(tmp_path / "t.sqlite"))
    old, edge, new = (store.record("chat", "answer", input=i) for i in range(3))
    _age(store, old, 91)
    _age(store, edge, 89)
    assert store.prune(90) == 1
    assert {t["id"] for t in store.list()} == {edge, new}
    assert store.prune(0) == 0 and len(store.list()) == 2  # 0 = keep for ever


def test_retention_setting(monkeypatch, caplog):
    monkeypatch.delenv("PLANZ_TRACE_RETENTION_DAYS", raising=False)
    assert retention_days() == 90
    monkeypatch.setenv("PLANZ_TRACE_RETENTION_DAYS", "14")
    assert retention_days() == 14
    monkeypatch.setenv("PLANZ_TRACE_RETENTION_DAYS", "0")
    assert retention_days() == 0
    with caplog.at_level(logging.ERROR):
        monkeypatch.setenv("PLANZ_TRACE_RETENTION_DAYS", "two weeks")
        assert retention_days() == 90
    assert "two weeks" in caplog.text


def test_old_traces_go_when_a_new_one_is_recorded_at_most_once_a_day(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_TRACE_RETENTION_DAYS", "30")
    store = TraceStore(str(tmp_path / "t.sqlite"))
    first = store.record("chat", "answer", input="a")  # the first record also runs the daily clean-up
    _age(store, first, 31)
    second = store.record("chat", "answer", input="b")
    assert {t["id"] for t in store.list()} == {first, second}  # cleaned up moments ago: not again yet
    store._last_prune -= 25 * 3600
    third = store.record("chat", "answer", input="c")
    assert {t["id"] for t in store.list()} == {second, third}


def test_a_failing_clean_up_does_not_lose_the_trace(tmp_path, monkeypatch, caplog):
    store = TraceStore(str(tmp_path / "t.sqlite"))
    monkeypatch.setattr(store, "prune", lambda days=None: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    with caplog.at_level(logging.ERROR):
        assert store.record("chat", "answer", input="a") is not None
    assert "Old traces not deleted" in caplog.text


def test_usage_summary_groups_by_workflow_and_model(tmp_path):
    store = TraceStore(str(tmp_path / "t.sqlite"))
    use = {"prompt_tokens": 100, "completion_tokens": 20, "llm_calls": 1, "cost_usd": 0.5}
    store.record("chat", "answer", input=1, model="gpt-6-luna", usage=use)
    store.record("chat", "act", input=2, model="gpt-6-luna", usage=use)
    store.record("schedule", "generate", input=3, model="gemma4:12b",
                 usage={"prompt_tokens": 7, "completion_tokens": 3, "llm_calls": 2, "cost_usd": None})
    old = store.record("chat", "answer", input=4, model="gpt-6-luna", usage=use)
    _age(store, old, 10)
    assert store.usage(days=7) == [
        {"workflow": "chat", "model": "gpt-6-luna", "traces": 2, "llm_calls": 2, "prompt_tokens": 200,
         "completion_tokens": 40, "cost_usd": 1.0},
        {"workflow": "schedule", "model": "gemma4:12b", "traces": 1, "llm_calls": 2, "prompt_tokens": 7,
         "completion_tokens": 3, "cost_usd": None}]
    assert store.usage(days=30)[0]["traces"] == 3


def test_latest_id_finds_the_trace_a_request_made(tmp_path):
    store = TraceStore(str(tmp_path / "t.sqlite"))
    assert store.last_id() == 0 and store.latest_id("chat", "c1") is None
    earlier = store.record("chat", "answer", input=1, subject_id="c1")
    before = store.last_id()
    assert before == earlier and store.latest_id("chat", "c1", after_id=before) is None  # nothing new yet
    store.record("chat", "act", input=2, subject_id="c1")
    other = store.record("chat", "answer", input=3, subject_id="c2")
    mine = store.record("chat", "answer", input=4, subject_id="c1")
    store.record("schedule", "generate", input=5, subject_id="c1")
    assert store.latest_id("chat", "c1", after_id=before) == mine != other


# ---------- feedback ----------

def test_feedback_store_keeps_ratings_and_survives_trace_clean_up(tmp_path):
    path = str(tmp_path / "t.sqlite")
    traces, feedback = TraceStore(path), FeedbackStore(path)
    trace_id = traces.record("chat", "answer", input="q", subject_id="c1")
    first = feedback.add("down", conversation_id="c1", trace_id=trace_id, comment="  sai ngay, key sk-abc123  ",
                         project_id="7", user_id=3)
    feedback.add("up", conversation_id="c2")
    _age(traces, trace_id, 400)
    assert traces.prune(90) == 1
    rows = feedback.list()
    assert [r["rating"] for r in rows] == ["up", "down"]
    assert rows[1] == {"id": first, "created_at": rows[1]["created_at"], "conversation_id": "c1", "trace_id": trace_id,
                       "rating": "down", "comment": "sai ngay, key sk-***", "project_id": "7", "user_id": "3"}
    assert feedback.list(rating="down")[0]["id"] == first and feedback.counts() == {"up": 1, "down": 1}
    with pytest.raises(ValueError, match="rating"):
        feedback.add("meh", conversation_id="c1")
    with pytest.raises(ValueError, match="conversation_id or a trace_id"):
        feedback.add("up")


@pytest.fixture
def feedback_api(monkeypatch, tmp_path):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    for name in ("modules.routers.feedback_router", "modules.routers.trace_router"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.feedback_router", "modules.routers").feedback_router)
    app.include_router(import_skipping_init("modules.routers.trace_router", "modules.routers").trace_router)
    limits.limiter.reset()
    yield TestClient(app)
    limits.limiter.reset()


def test_feedback_is_saved_and_read_back_by_the_admin(feedback_api, monkeypatch):
    saved = feedback_api.post("/chat/feedback", json={"conversation_id": "c1", "trace_id": 12, "rating": "down",
                                                      "comment": "tra loi sai han chot", "project_id": "7",
                                                      "user_id": 3})
    assert saved.status_code == 201 and saved.json()["status"] == "saved"
    assert feedback_api.post("/chat/feedback", json={"conversation_id": "c1", "rating": "up"}).status_code == 201

    assert feedback_api.get("/traces/feedback").status_code == 404  # traces and feedback are admin-only
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    listing = feedback_api.get("/traces/feedback").json()
    assert listing["counts"] == {"up": 1, "down": 1}
    assert listing["data"][1]["comment"] == "tra loi sai han chot" and listing["data"][1]["trace_id"] == 12
    assert len(feedback_api.get("/traces/feedback?rating=down").json()["data"]) == 1
    assert feedback_api.get("/traces/feedback?rating=meh").status_code == 400


@pytest.mark.parametrize("body,field", [
    ({"rating": "up"}, "conversation_id"),
    ({"conversation_id": "c1", "rating": "great"}, "rating"),
    ({"conversation_id": "c1"}, "rating"),
    ({"conversation_id": "c1", "rating": "up", "comment": "x" * 5000}, "comment"),
], ids=["no-id", "bad-rating", "no-rating", "long-comment"])
def test_feedback_that_cannot_be_used_is_refused_with_the_reason(feedback_api, body, field):
    answer = feedback_api.post("/chat/feedback", json=body)
    assert answer.status_code == 422 and field in str(answer.json()["detail"])


def test_feedback_follows_the_auth_mode_and_the_rate_limit(feedback_api, monkeypatch):
    secret = "test-secret-0123456789abcdef-0123456789"
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", secret)
    body = {"conversation_id": "c1", "rating": "up", "project_id": "7", "user_id": 3}
    token = {"Authorization": "Bearer " + auth.mint_token(7, 3, secret=secret)}
    assert feedback_api.post("/chat/feedback", json=body).status_code == 401
    assert feedback_api.post("/chat/feedback", json={**body, "user_id": 4}, headers=token).status_code == 403
    assert feedback_api.post("/chat/feedback", json=body, headers=token).status_code == 201
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "1")
    limits.limiter.reset()
    assert feedback_api.post("/chat/feedback", json=body, headers=token).status_code == 201
    assert feedback_api.post("/chat/feedback", json=body, headers=token).status_code == 429


def test_feedback_that_cannot_be_saved_is_an_error_not_a_silent_loss(feedback_api, monkeypatch):
    module = sys.modules["modules.routers.feedback_router"]

    def broken():
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(module, "default_feedback_store", broken)
    answer = feedback_api.post("/chat/feedback", json={"conversation_id": "c1", "rating": "up"})
    assert answer.status_code == 503 and "could not be saved" in answer.json()["detail"]


# ---------- /chat returns the id to rate ----------

CHAT = {"conversation_id": "c-9", "project_id": "7", "user_id": 3, "workspace_link": None, "message": "con viec nao tre?"}


def test_chat_returns_the_trace_id_of_this_turn(monkeypatch, tmp_path):
    client = api_fakes.client(monkeypatch, tmp_path)
    try:
        def answer(self, conversation_id, project_id, user_id, workspace_link, message):
            with traced("chat", "act", {"message": message}, subject_id=conversation_id):
                pass
            with traced("chat", "answer", {"message": message}, subject_id=conversation_id) as span:
                span.output = "2 viec tre"
            return "2 viec tre"

        default_store().record("chat", "answer", input="an earlier turn", subject_id="c-9")
        monkeypatch.setattr(api_fakes.FakeChain, "generate_response", answer)
        body = client.post("/chat", json=CHAT).json()
        assert body["conversation_id"] == "c-9" and body["message"] == "2 viec tre"
        trace = default_store().get(body["trace_id"])
        assert trace["step"] == "answer" and trace["output"] == "2 viec tre"

        # A turn that wrote no trace has no id, never an earlier turn's.
        monkeypatch.setattr(api_fakes.FakeChain, "generate_response", lambda self, *a: "khong co trace")
        assert client.post("/chat", json=CHAT).json()["trace_id"] is None
        # The greeting for an empty message calls nothing.
        assert client.post("/chat", json={**CHAT, "message": None}).json()["trace_id"] is None
        monkeypatch.setenv("PLANZ_TRACES", "off")
        monkeypatch.setattr(api_fakes.FakeChain, "generate_response", answer)
        off = client.post("/chat", json=CHAT)
        assert off.status_code == 200 and off.json()["trace_id"] is None
    finally:
        api_fakes.forget_routers()


def test_admin_usage_endpoint_sums_tokens_and_cost(feedback_api, monkeypatch):
    use = {"prompt_tokens": 100, "completion_tokens": 20, "llm_calls": 1, "cost_usd": 0.25}
    default_store().record("chat", "answer", input=1, model="gpt-6-luna", usage=use)
    default_store().record("chat", "act", input=2, model="gpt-6-luna", usage=use)
    assert feedback_api.get("/traces/usage").status_code == 404
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    assert feedback_api.get("/traces/usage?days=1").json()["data"] == [
        {"workflow": "chat", "model": "gpt-6-luna", "traces": 2, "llm_calls": 2, "prompt_tokens": 200,
         "completion_tokens": 40, "cost_usd": 0.5}]
    assert feedback_api.get("/traces/usage?days=0").status_code == 422


def test_feedback_cannot_be_attached_to_another_owners_answer(feedback_api, monkeypatch):
    from modules.services import auth
    from modules.services.trace_store import default_store
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    mine = default_store().record("chat", "answer", input="q", subject_id=auth.conversation_key("7", 3, "c1"))
    theirs = default_store().record("chat", "answer", input="q", subject_id=auth.conversation_key("8", 4, "c9"))
    assert mine and theirs
    base = {"rating": "down", "project_id": "7", "user_id": 3}
    assert feedback_api.post("/chat/feedback", json={**base, "trace_id": mine}).status_code == 201
    # someone else's answer, and nothing else to file the rating under: refused
    assert feedback_api.post("/chat/feedback", json={**base, "trace_id": theirs}).status_code == 404
    # with the caller's own conversation id the rating is kept, without the foreign trace
    kept = feedback_api.post("/chat/feedback", json={**base, "trace_id": theirs, "conversation_id": "c1"})
    assert kept.status_code == 201
    rows = feedback_api.get("/traces/feedback").json()["data"]
    assert [r["trace_id"] for r in rows if r["id"] == kept.json()["id"]] == [None]
    assert theirs not in [r["trace_id"] for r in rows]
