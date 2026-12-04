"""Templates and the template planner: structure, absolute dates, money lines, date shift, API."""
import json
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import import_skipping_init
from modules.services.template_planner import (build_event, event_summary, first_birthday_options, load_templates,
                                               shift_event_date, TEMPLATE_DIR)

TODAY = date(2026, 12, 2)


def test_all_templates_load_and_are_ascii():
    files = sorted(TEMPLATE_DIR.glob("*.json"))
    templates = load_templates()
    assert {p.stem for p in files} == set(templates) == {"wedding_north", "thoi_noi", "tat_nien"}
    for p in files:
        p.read_bytes().decode("ascii")  # raises on any non-ASCII byte
        assert json.loads(p.read_text())["sources"], f"{p.name} has no sources"


def test_broken_template_is_skipped(tmp_path):
    good = (TEMPLATE_DIR / "tat_nien.json").read_text()
    (tmp_path / "good.json").write_text(good)
    bad = json.loads(good)
    bad["id"] = "bad"
    bad["tasks"][0]["sub_event"] = "nope"
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    (tmp_path / "broken.json").write_text("{not json")
    assert set(load_templates(tmp_path)) == {"tat_nien"}


def test_wedding_dates_are_absolute():
    e = build_event("wedding_north", date(2027, 4, 18), guests=250, budget_text="300tr", today=TODAY)
    subs = {s.key: s.date for s in e.sub_events}
    assert subs["an_hoi"] == date(2027, 4, 11) and subs["lai_mat"] == date(2027, 4, 19)
    assert all(t.due_date for t in e.tasks)
    assert [t.due_date for t in e.tasks] == sorted(t.due_date for t in e.tasks)
    catering = e.money_lines[0]
    assert catering.planned == 150_000_000  # 250 guests x 500k-700k, midpoint
    assert any("draft" in w for w in e.warnings)
    assert any("before today" in w for w in e.warnings)
    assert event_summary(e)["status"] == "within_budget"


def test_over_budget_is_flagged():
    e = build_event("wedding_north", date(2027, 4, 18), guests=500, budget_text="200tr", today=TODAY)
    assert event_summary(e)["status"] == "over_budget"
    assert any("exceed the budget" in w for w in e.warnings)


def test_dropping_a_sub_event_rescales_the_budget():
    e = build_event("thoi_noi", date(2027, 1, 15), guests=40, budget_text="15-20tr", sub_events=[], today=TODAY)
    assert [s.key for s in e.sub_events] == ["le_cung"]
    assert all(t.sub_event == "le_cung" for t in e.tasks)
    assert event_summary(e)["planned_out"] == "20000000"


def test_no_budget_leaves_amounts_empty():
    e = build_event("tat_nien", date(2027, 1, 23), today=TODAY)
    assert all(m.planned is None for m in e.money_lines)


def test_shift_moves_open_items_only():
    e = build_event("tat_nien", date(2027, 1, 23), budget_text="400tr", today=TODAY)
    done, pinned, open_task = e.tasks[0], e.tasks[1], e.tasks[2]
    done.status, pinned.pinned_date = "done", True
    kept = {done.id: done.due_date, pinned.id: pinned.due_date}
    open_before = open_task.due_date
    e.money_lines[0].paid = "deposit_paid"
    e.money_lines[0].vendor = "Nha hang A"
    result = shift_event_date(e, date(2027, 1, 30))
    assert e.date == date(2027, 1, 30)
    by_id = {t.id: t for t in e.tasks}
    assert all(by_id[i].due_date == d for i, d in kept.items())
    assert by_id[open_task.id].due_date == open_before + timedelta(days=7)
    assert any(c["kind"] == "task" for c in result["changes"])
    assert result["vendors_to_call"][0]["vendor"] == "Nha hang A"


def test_thoi_noi_options_are_choices_not_advice():
    r = first_birthday_options(date(2026, 1, 10), TODAY)
    assert [o["read_as"] for o in r["options"]] == ["solar", "lunar", "lunar", "lunar"]
    assert r["options"][0]["solar"] == "2027-01-10"
    assert r["options"][1]["lunar"] == "22/11/2026"
    assert "family chooses" in r["note"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    import sys
    sys.modules.pop("modules.routers.plan_router", None)
    router = import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_api_create_get_shift(client):
    assert {t["id"] for t in client.get("/templates").json()["data"]} == {"wedding_north", "thoi_noi", "tat_nien"}
    dates = client.post("/dates/parse", json={"text": "tam 15/1", "today": "2026-12-02"}).json()["data"]
    assert len(dates["candidates"]) == 2
    r = client.post("/events", json={"template_id": "thoi_noi", "date": dates["candidates"][1]["solar"],
                                     "date_read_as": "lunar", "guests": 40, "budget": "15-20tr",
                                     "workspace_id": "w1"})
    assert r.status_code == 201, r.text
    event = r.json()["event"]
    assert event["lunar_date"] == "15/1/2027" and event["date_read_as"] == "lunar"
    assert client.get(f"/events/{event['id']}").json()["event"]["id"] == event["id"]
    assert len(client.get("/workspaces/w1/events").json()["data"]) == 1
    moved = client.post(f"/events/{event['id']}/shift-date", json={"new_date": "2027-02-27"}).json()
    assert moved["event"]["date"] == "2027-02-27" and moved["changes"]


def test_api_errors(client):
    assert client.post("/events", json={"template_id": "nope", "date": "2027-01-01"}).status_code == 400
    assert client.post("/events", json={"template_id": "wedding_north", "date": "2027-01-01",
                                        "sub_events": ["xyz"]}).status_code == 400
    assert client.get("/events/missing").status_code == 404
    assert client.post("/events", json={"template_id": "tat_nien", "date": "31/12"}).status_code == 422
