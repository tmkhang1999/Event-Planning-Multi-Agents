"""Request size limits, the /description cap, the per-caller rate limit and the request deadline."""
import logging
import sys
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api_fakes
from conftest import import_skipping_init
from modules.services import auth, limits

CHAT = {"conversation_id": None, "project_id": "7", "user_id": 3, "workspace_link": None, "message": "hi"}
TRY = {"conversation_id": None, "message": "dam cuoi 300 khach"}


@pytest.fixture
def api(monkeypatch, tmp_path):
    limits.limiter.reset()
    yield api_fakes.client(monkeypatch, tmp_path)
    api_fakes.forget_routers()
    limits.limiter.reset()


def _tables(before=(), on=(), after=()):
    import json
    return {"table_before_event_day": json.dumps(list(before)), "table_on_the_event_day": json.dumps(list(on)),
            "table_after_the_event_day": json.dumps(list(after))}


# ---------- settings ----------

def test_a_bad_setting_falls_back_to_the_default_and_says_why(monkeypatch, caplog):
    monkeypatch.delenv("PLANZ_MAX_DESCRIPTION_TASKS", raising=False)
    assert limits.max_description_tasks() == 60
    monkeypatch.setenv("PLANZ_MAX_DESCRIPTION_TASKS", "5")
    assert limits.max_description_tasks() == 5
    with caplog.at_level(logging.ERROR):
        monkeypatch.setenv("PLANZ_MAX_DESCRIPTION_TASKS", "many")
        assert limits.max_description_tasks() == 60
        monkeypatch.setenv("PLANZ_MAX_DESCRIPTION_TASKS", "0")  # zero tasks would refuse every request
        assert limits.max_description_tasks() == 60
    assert "'many'" in caplog.text and "below 1" in caplog.text


# ---------- sizes ----------

def test_a_chat_message_over_the_limit_is_refused_before_the_model(api):
    ok = api.post("/chat", json={**CHAT, "message": "x" * limits.MAX_MESSAGE_CHARS})
    assert ok.status_code == 200
    long = api.post("/chat", json={**CHAT, "message": "x" * (limits.MAX_MESSAGE_CHARS + 1)})
    assert long.status_code == 422
    detail = long.json()["detail"][0]
    assert detail["loc"] == ["body", "message"] and str(limits.MAX_MESSAGE_CHARS) in detail["msg"]
    assert [c for c in api_fakes.FakeChain.calls if c[0] == "chat"] == [("chat", "x" * limits.MAX_MESSAGE_CHARS)]


def test_other_chat_fields_are_limited_too(api):
    assert api.post("/chat", json={**CHAT, "conversation_id": "c" * 101}).status_code == 422
    assert api.post("/chat", json={**CHAT, "workspace_link": "https://x/" + "a" * 500}).status_code == 422
    # Fields stay required-but-nullable, as before.
    assert api.post("/chat", json={k: v for k, v in CHAT.items() if k != "workspace_link"}).status_code == 422


def test_try_takes_a_short_brief_schedule_a_longer_document(api):
    long = api.post("/try", json={**TRY, "message": "x" * (limits.MAX_MESSAGE_CHARS + 1)})
    assert long.status_code == 413 and f"at most {limits.MAX_MESSAGE_CHARS}" in long.json()["detail"]
    assert api.post("/try", json={**TRY, "message": "x" * (limits.MAX_PAYLOAD_CHARS + 1)}).status_code == 422
    assert api.post("/dependency", json={"message": "x" * (limits.MAX_PAYLOAD_CHARS + 1)}).status_code == 422
    assert not api_fakes.FakeChain.calls


def test_report_project_id_must_be_digits(api):
    """The weekly report writes the id into its SQL text."""
    assert api.post("/report", json={"project_id": "7"}).status_code == 200
    assert api.post("/report", json={"project_id": " 7 "}).status_code == 200
    for bad in ("7 OR 1=1", "7; DROP TABLE planz_tasks", "abc", ""):
        assert api.post("/report", json={"project_id": bad}).status_code == 422, bad
    missing = api.post("/report", json={"project_id": None})
    assert missing.status_code == 400 and "required" in missing.json()["detail"]
    assert [c for c in api_fakes.FakeChain.calls if c[0] == "report"] == [("report", "7"), ("report", " 7 ")]


# ---------- /description ----------

def test_description_answers_each_task(api):
    answer = api.post("/description", json=_tables(before=["dat tiec", "in thiep"], on=["don khach"]))
    assert answer.status_code == 200
    assert answer.json()["data"] == {"table_before_event_day": {"dat tiec": "steps for dat tiec",
                                                                "in thiep": "steps for in thiep"},
                                     "table_on_the_event_day": {"don khach": "steps for don khach"},
                                     "table_after_the_event_day": {}}


def test_description_refuses_too_many_tasks_without_calling_the_model(api, monkeypatch):
    monkeypatch.setenv("PLANZ_MAX_DESCRIPTION_TASKS", "3")
    answer = api.post("/description", json=_tables(before=["a", "b"], on=["c"], after=["d"]))
    assert answer.status_code == 413
    assert "4 tasks" in answer.json()["detail"] and "at most 3" in answer.json()["detail"]
    assert not api_fakes.FakeChain.calls
    assert api.post("/description", json=_tables(before=["a", "b"], on=["c"])).status_code == 200


@pytest.mark.parametrize("task", [{"title": "a"}, ["a"], 5, "", "   ", "x" * 301],
                         ids=["dict", "list", "number", "empty", "blank", "too-long"])
def test_description_tasks_must_be_short_text(api, task):
    answer = api.post("/description", json=_tables(on=["ok", task]))
    assert answer.status_code == 400 and "table_on_the_event_day" in answer.json()["detail"]
    assert not api_fakes.FakeChain.calls


# ---------- rate limit ----------

def test_limiter_counts_a_sliding_window_per_caller():
    clock = [0.0]
    lim = limits.RateLimiter(now=lambda: clock[0])
    assert [lim.retry_after("a", 2) for _ in range(2)] == [0.0, 0.0]
    assert lim.retry_after("a", 2) == pytest.approx(60.0)
    assert lim.retry_after("b", 2) == 0.0          # another caller has its own count
    clock[0] = 45.0
    assert lim.retry_after("a", 2) == pytest.approx(15.0)
    clock[0] = 60.0
    assert lim.retry_after("a", 2) == 0.0          # the first call has left the window
    assert lim.retry_after("a", 0) == 0.0          # 0 = no limit


def test_limiter_forgets_idle_callers(monkeypatch):
    clock = [0.0]
    lim = limits.RateLimiter(now=lambda: clock[0])
    monkeypatch.setattr(limits, "MAX_TRACKED_CALLERS", 3)
    for key in "abc":
        lim.retry_after(key, 5)
    clock[0] = 120.0
    lim.retry_after("d", 5)
    assert set(lim._calls) == {"d"}


def test_planner_calls_are_limited_per_caller(api, monkeypatch):
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "2")
    assert [api.post("/try", json=TRY).status_code for _ in range(2)] == [200, 200]
    over = api.post("/try", json=TRY)
    assert over.status_code == 429
    assert int(over.headers["retry-after"]) >= 1 and "at most 2 a minute" in over.json()["detail"]
    # One count for all planner endpoints, not one each.
    assert api.post("/description", json=_tables(on=["a"])).status_code == 429
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "0")
    assert api.post("/try", json=TRY).status_code == 200


def test_chat_is_limited_per_user_in_the_body(api, monkeypatch):
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "1")
    assert api.post("/chat", json=CHAT).status_code == 200
    assert api.post("/chat", json=CHAT).status_code == 429
    assert api.post("/chat", json={**CHAT, "user_id": 4}).status_code == 200


def test_with_a_token_the_tokens_user_is_counted(api, monkeypatch):
    secret = "test-secret-0123456789abcdef-0123456789"
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", secret)
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "1")
    user3 = {"Authorization": "Bearer " + auth.mint_token(user_id=3, secret=secret)}
    user4 = {"Authorization": "Bearer " + auth.mint_token(user_id=4, secret=secret)}
    assert api.post("/try", json=TRY, headers=user3).status_code == 200
    assert api.post("/try", json=TRY, headers=user3).status_code == 429
    assert api.post("/try", json=TRY, headers=user4).status_code == 200
    # A request without a token is refused before it is counted.
    assert api.post("/try", json=TRY).status_code == 401


def test_a_server_caller_is_counted_per_end_user_or_with_its_own_budget(api, monkeypatch):
    """All users of the backend come from one address: counting the address would let one use up everyone's minute."""
    key = "backend-key-0123456789abcdef-0123456789"
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_API_KEYS", f"backend:{key}")
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "1")
    monkeypatch.setenv("PLANZ_SERVICE_RATE_LIMIT_PER_MIN", "3")
    server = {"X-API-Key": key}
    # no end user named: the server's own, larger budget
    assert [api.post("/try", json=TRY, headers=server).status_code for _ in range(4)] == [200, 200, 200, 429]
    # an end user named in the header, or in the body, has their own minute
    for user in ("41", "42"):
        named = {**server, "X-PlanZ-User": user}
        assert [api.post("/try", json=TRY, headers=named).status_code for _ in range(2)] == [200, 429], user
    assert [api.post("/chat", json={**CHAT, "user_id": 50}, headers=server).status_code for _ in range(2)] == [200, 429]
    # a name that is not an id is ignored, not trusted as a new caller each time
    odd = {**server, "X-PlanZ-User": "a b; DROP"}
    assert api.post("/try", json=TRY, headers=odd).status_code == 429


def test_the_end_user_header_means_nothing_without_a_key(api, monkeypatch):
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "1")
    assert api.post("/try", json=TRY, headers={"X-PlanZ-User": "41"}).status_code == 200
    assert api.post("/try", json=TRY, headers={"X-PlanZ-User": "42"}).status_code == 429  # same address


def test_plan_router_limits_only_the_routes_that_may_call_a_model(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "1")
    limits.limiter.reset()
    sys.modules.pop("modules.routers.plan_router", None)
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router)
    c = TestClient(app)
    try:
        event_id = c.post("/events", json={"template_id": "wedding_north", "date": "2027-04-18", "guests": 250,
                                           "budget": "300tr"}).json()["event"]["id"]
        assert [c.get(f"/events/{event_id}").status_code for _ in range(3)] == [200, 200, 200]
        assert c.post(f"/events/{event_id}/ask", json={"question": "con bao nhieu viec?"}).status_code == 200
        assert c.post(f"/events/{event_id}/commands", json={"text": "da coc nha hang 10tr"}).status_code == 429
        long = c.post(f"/events/{event_id}/ops", json={"ops": [], "text": "x" * (limits.MAX_MESSAGE_CHARS + 1)})
        assert long.status_code == 422
        assert c.post("/dates/parse", json={"text": "x" * (limits.MAX_MESSAGE_CHARS + 1)}).status_code == 422
    finally:
        sys.modules.pop("modules.routers.plan_router", None)
        limits.limiter.reset()


# ---------- deadline ----------

def _slow_app(seconds):
    app = FastAPI()
    app.add_middleware(limits.DeadlineMiddleware, seconds=seconds)
    done = []

    @app.get("/slow")
    def slow(wait: float = 0.5):  # a plain def on a worker thread, like the real handlers
        time.sleep(wait)
        done.append(wait)
        return {"ok": True}

    @app.get("/boom")
    def boom():
        raise RuntimeError("broken handler")

    return app, done


def test_a_request_over_the_deadline_gets_504_and_the_caller_stops_waiting():
    app, done = _slow_app(0.1)
    start = time.perf_counter()
    answer = TestClient(app).get("/slow?wait=0.6")
    waited = time.perf_counter() - start
    assert answer.status_code == 504
    assert answer.json()["error"] == "request_timeout" and "0.1 seconds" in answer.json()["message"]
    assert waited < 0.5 and not done  # answered before the handler finished


def test_a_request_inside_the_deadline_is_untouched():
    app, done = _slow_app(5)
    answer = TestClient(app).get("/slow?wait=0.01")
    assert answer.status_code == 200 and answer.json() == {"ok": True} and done == [0.01]


def test_the_deadline_does_not_hide_a_failing_handler():
    app, _ = _slow_app(5)
    assert TestClient(app, raise_server_exceptions=False).get("/boom").status_code == 500


def test_deadline_is_read_from_the_environment_and_zero_turns_it_off(monkeypatch):
    app = FastAPI()
    app.add_middleware(limits.DeadlineMiddleware)

    @app.get("/slow")
    def slow():
        time.sleep(1.2)
        return {"ok": True}

    monkeypatch.setenv("PLANZ_REQUEST_TIMEOUT_S", "1")
    assert TestClient(app).get("/slow").status_code == 504
    monkeypatch.setenv("PLANZ_REQUEST_TIMEOUT_S", "0")
    assert TestClient(app).get("/slow").status_code == 200
