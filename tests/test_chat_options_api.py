"""POST /chat with options: what the endpoint passes to the chain and what it sends back. The chain is
replaced (api_fakes), so these need no database and no model; the chat's own behaviour is in test_sql_agent."""
import pytest

import api_fakes
from conftest import import_graph_module

BODY = {"conversation_id": None, "project_id": "7", "user_id": 5, "workspace_link": "", "message": "Mai lam gi"}
OPTIONS = {"id": "ch_abc", "mode": "required", "question": "Which Mai?", "allow_text": True,
           "items": [{"key": "1", "label": "Mai Tran", "detail": "3 tasks", "type": "person"},
                     {"key": "2", "label": "Mai Le", "detail": "", "type": "person"}]}


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("PLANZ_AUTH_MODE", "off")
    yield api_fakes.client(monkeypatch, tmp_path)
    api_fakes.forget_routers()


def test_the_pick_the_server_applied_is_reported(api, monkeypatch):
    _turns(monkeypatch, {"message": "<p>3 tasks</p>", "options": None, "picked": {"id": "ch_abc", "key": "2"}})
    r = api.post("/chat", json={**BODY, "conversation_id": "conv-1", "message": "2"})
    assert r.json()["picked"] == {"id": "ch_abc", "key": "2"}


def _turns(monkeypatch, answer):
    seen = []

    def turn(self, conversation_id, project_id, user_id, workspace_link, message, choice=None, accept_options=False):
        seen.append({"message": message, "choice": choice, "accept_options": accept_options})
        return answer(choice) if callable(answer) else answer
    monkeypatch.setattr(api_fakes.FakeChain, "generate_turn", turn)
    return seen


def test_options_are_returned_with_the_answer(api, monkeypatch):
    seen = _turns(monkeypatch, {"message": "<p>Which Mai?</p>", "options": OPTIONS})
    r = api.post("/chat", json={**BODY, "accept_options": True})
    assert r.status_code == 200 and r.json()["options"] == OPTIONS and r.json()["message"] == "<p>Which Mai?</p>"
    assert seen == [{"message": "Mai lam gi", "choice": None, "accept_options": True}]


def test_a_client_that_knows_nothing_about_options_is_unchanged(api, monkeypatch):
    seen = _turns(monkeypatch, {"message": "<p>ok</p>", "options": None})
    r = api.post("/chat", json=BODY)
    assert r.status_code == 200 and r.json()["options"] is None
    assert seen[0]["accept_options"] is False and seen[0]["choice"] is None


def test_a_pick_reaches_the_chain_even_with_no_message(api, monkeypatch):
    seen = _turns(monkeypatch, {"message": "<p>3 tasks</p>", "options": None})
    r = api.post("/chat", json={**BODY, "conversation_id": "conv-1", "message": "",
                                "choice": {"id": "ch_abc", "key": "2"}})
    assert r.status_code == 200 and r.json()["message"] == "<p>3 tasks</p>" and r.json()["picked"] is None
    assert seen == [{"message": "", "choice": {"id": "ch_abc", "key": "2"}, "accept_options": False}]


def test_a_pick_that_is_no_longer_open_is_a_409_with_a_plain_reason(api, monkeypatch):
    choices = import_graph_module("modules.services.graphs.event_database.choices")

    def closed(choice):
        raise choices.Expired("these options are no longer open")
    _turns(monkeypatch, closed)
    r = api.post("/chat", json={**BODY, "message": "", "choice": {"id": "ch_old", "key": "1"}})
    assert r.status_code == 409 and "no longer open" in r.json()["detail"]


@pytest.mark.parametrize("choice", [{"id": "", "key": "1"}, {"id": "ch_abc"}, {"id": "ch_abc", "key": "x" * 9}, "1"])
def test_a_malformed_pick_is_refused_before_the_chain(api, monkeypatch, choice):
    seen = _turns(monkeypatch, {"message": "<p>ok</p>", "options": None})
    assert api.post("/chat", json={**BODY, "choice": choice}).status_code == 422 and seen == []


def test_no_message_and_no_pick_still_greets(api, monkeypatch):
    seen = _turns(monkeypatch, {"message": "<p>ok</p>", "options": None})
    r = api.post("/chat", json={**BODY, "message": ""})
    assert r.status_code == 200 and "help you" in r.json()["message"] and r.json()["options"] is None and seen == []
