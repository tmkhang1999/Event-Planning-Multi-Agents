"""Step 4: share links for people without an account, reminders, and a safer date shift.

Written before the code (test-first).
"""
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import import_skipping_init
from modules.services.event_model import Owner
from modules.services.reminders import REMINDER_DAYS, ReminderOutbox, digest, due_items, reminders_for, run_reminders
from modules.services.share_links import ShareLinkStore, guest_view
from modules.services.template_planner import build_event

TODAY = date(2026, 12, 3)


def _wedding():
    return build_event("wedding_north", date(2027, 4, 18), guests=250, budget_text="300tr", today=TODAY)


# ---------- share links ----------

def test_token_is_shown_once_and_stored_hashed(tmp_path):
    store = ShareLinkStore(str(tmp_path / "s.sqlite"))
    link, token = store.create("ev1", label="Nha gai", role="helper", event_date=date(2027, 4, 18))
    assert len(token) >= 20 and token not in str(store.list("ev1"))
    assert store.resolve(token)["id"] == link["id"]
    assert link["expires_on"] == "2027-05-02"  # two weeks after the event, for settling up
    assert store.resolve("wrong-token") is None


def test_revoked_or_expired_links_stop_working(tmp_path):
    store = ShareLinkStore(str(tmp_path / "s.sqlite"))
    link, token = store.create("ev1", label="Lan", role="viewer", event_date=date(2027, 4, 18))
    store.revoke("ev1", link["id"])
    assert store.resolve(token) is None
    _, old = store.create("ev1", label="Old", role="viewer", expires_on=date(2026, 12, 1))
    assert store.resolve(old, today=TODAY) is None


def test_guest_view_hides_money_unless_allowed():
    event = _wedding()
    view = guest_view(event, {"id": "l1", "role": "helper", "label": "Nha gai", "include_money": False})
    assert "money_lines" not in view and view["tasks"] and view["title"] == event.title
    assert all("claimable" in t for t in view["tasks"])
    with_money = guest_view(event, {"id": "l1", "role": "viewer", "label": "x", "include_money": True})
    assert with_money["money_lines"] and "estimate_note" not in with_money["money_lines"][0]


# ---------- reminders ----------

def _task_due_in(event, days):
    task = next(t for t in event.tasks if t.status == "todo")
    task.due_date = TODAY + timedelta(days=days)
    return task


def test_reminders_fire_on_the_listed_days_only():
    assert REMINDER_DAYS == (7, 3, 1, 0)
    event = _wedding()
    for t in event.tasks:
        t.due_date = TODAY + timedelta(days=30)
    for m in event.money_lines:
        m.deposit_due = m.balance_due = None
    task = _task_due_in(event, 3)
    task.owner = Owner(kind="person", name="Lan")
    items = reminders_for(event, TODAY)
    assert [(i["item_id"], i["days_left"]) for i in items] == [(task.id, 3)]
    assert items[0]["owner"]["name"] == "Lan" and items[0]["text"].isascii()
    task.status = "done"
    assert reminders_for(event, TODAY) == []


def test_payments_are_reminded_until_paid():
    event = _wedding()
    line = next(m for m in event.money_lines if m.deposit)
    line.deposit_due, line.balance_due = TODAY + timedelta(days=1), TODAY + timedelta(days=60)
    kinds = {(i["item_id"], i["kind"]) for i in due_items(event, TODAY)}
    assert (line.id, "deposit") in kinds and (line.id, "balance") in kinds
    line.paid = "deposit_paid"
    kinds = {(i["item_id"], i["kind"]) for i in due_items(event, TODAY)}
    assert (line.id, "deposit") not in kinds and (line.id, "balance") in kinds


def test_digest_groups_by_day_and_filters_by_owner():
    event = _wedding()
    for t in event.tasks:
        t.due_date = TODAY + timedelta(days=30)
    late, today_t, soon = event.tasks[0], event.tasks[1], event.tasks[2]
    late.due_date, today_t.due_date, soon.due_date = TODAY - timedelta(days=2), TODAY, TODAY + timedelta(days=5)
    for t in (late, today_t, soon):
        t.owner = Owner(kind="person", name="Lan")
    d = digest(event, TODAY, owner="lan")
    assert [i["item_id"] for i in d["overdue"]] == [late.id]
    assert [i["item_id"] for i in d["today"]] == [today_t.id]
    assert [i["item_id"] for i in d["next_7_days"]] == [soon.id]
    assert digest(event, TODAY, owner="Minh")["today"] == []


def test_running_the_job_twice_does_not_send_twice(tmp_path):
    event = _wedding()
    for t in event.tasks:
        t.due_date = TODAY + timedelta(days=30)
    for m in event.money_lines:
        m.deposit_due = m.balance_due = None
    _task_due_in(event, 1)
    sent = []

    class Sender:
        channel = "test"

        def send(self, item):
            sent.append(item["key"])
            return True, None

    outbox = ReminderOutbox(str(tmp_path / "o.sqlite"))
    first = run_reminders([event], TODAY, outbox, Sender())
    second = run_reminders([event], TODAY, outbox, Sender())
    assert first["sent"] == 1 and second["sent"] == 0 and second["already_sent"] == 1 and len(sent) == 1


def test_a_failed_send_is_recorded_and_retried(tmp_path):
    event = _wedding()
    for t in event.tasks:
        t.due_date = TODAY + timedelta(days=30)
    for m in event.money_lines:
        m.deposit_due = m.balance_due = None
    _task_due_in(event, 0)

    class Flaky:
        channel = "test"

        def __init__(self, ok):
            self.ok = ok

        def send(self, item):
            return (True, None) if self.ok else (False, "SMTP timeout")

    outbox = ReminderOutbox(str(tmp_path / "o.sqlite"))
    assert run_reminders([event], TODAY, outbox, Flaky(False))["failed"] == 1
    assert outbox.list(status="failed")[0]["error"] == "SMTP timeout"
    assert run_reminders([event], TODAY, outbox, Flaky(True))["sent"] == 1


# ---------- API ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    import sys
    for name in ("modules.routers.plan_router", "modules.routers.share_router"):
        sys.modules.pop(name, None)
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router)
    app.include_router(import_skipping_init("modules.routers.share_router", "modules.routers").share_router)
    return TestClient(app)


def _create(client):
    return client.post("/events", json={"template_id": "wedding_north", "date": "2027-04-18", "guests": 250,
                                        "budget": "300tr"}).json()["event"]


def test_guest_can_view_claim_and_tick_without_an_account(client):
    event = _create(client)
    r = client.post(f"/events/{event['id']}/share-links", json={"label": "Nha gai", "role": "helper"})
    assert r.status_code == 201
    token = r.json()["token"]
    assert r.json()["path"] == f"/s/{token}"

    view = client.get(f"/s/{token}").json()["data"]
    assert "money_lines" not in view
    task = next(t for t in view["tasks"] if t["claimable"])
    r = client.post(f"/s/{token}/tasks/{task['id']}/claim", json={"name": "Co Hoa"})
    assert r.status_code == 200
    r = client.post(f"/s/{token}/tasks/{task['id']}/status", json={"status": "done"})
    assert r.status_code == 200

    owner_view = client.get(f"/events/{event['id']}").json()["event"]
    t = next(x for x in owner_view["tasks"] if x["id"] == task["id"])
    assert t["status"] == "done" and t["owner"]["kind"] == "guest_link" and t["owner"]["name"] == "Co Hoa"
    last = owner_view["activity"][-1]
    assert last["source"] == "share_link" and "Nha gai" in last["actor"]


def test_guest_limits(client):
    event = _create(client)
    helper = client.post(f"/events/{event['id']}/share-links", json={"label": "A", "role": "helper"}).json()
    other = client.post(f"/events/{event['id']}/share-links", json={"label": "B", "role": "helper"}).json()
    viewer = client.post(f"/events/{event['id']}/share-links", json={"label": "C", "role": "viewer"}).json()
    task = next(t for t in client.get(f"/s/{helper['token']}").json()["data"]["tasks"] if t["claimable"])
    tid = task["id"]

    assert client.post(f"/s/{viewer['token']}/tasks/{tid}/claim", json={"name": "x"}).status_code == 403
    assert client.post(f"/s/{helper['token']}/tasks/{tid}/status", json={"status": "done"}).status_code == 403
    assert client.post(f"/s/{helper['token']}/tasks/{tid}/claim", json={"name": "An"}).status_code == 200
    assert client.post(f"/s/{other['token']}/tasks/{tid}/claim", json={"name": "Binh"}).status_code == 409
    assert client.post(f"/s/{other['token']}/tasks/{tid}/status", json={"status": "done"}).status_code == 403
    assert client.post(f"/s/{helper['token']}/tasks/missing/claim", json={"name": "An"}).status_code == 404

    links = client.get(f"/events/{event['id']}/share-links").json()["data"]
    assert len(links) == 3 and all("token" not in l for l in links)
    assert client.delete(f"/events/{event['id']}/share-links/{helper['link']['id']}").status_code == 200
    assert client.get(f"/s/{helper['token']}").status_code == 404
    assert client.get("/s/not-a-token").status_code == 404


def test_reminder_endpoints(client, monkeypatch):
    event = _create(client)
    r = client.get(f"/events/{event['id']}/digest", params={"today": "2027-04-11"}).json()["data"]
    assert set(r) >= {"overdue", "today", "next_7_days"}
    assert client.get(f"/events/{event['id']}/reminders", params={"today": "2027-04-11"}).status_code == 200
    assert client.post("/reminders/run").status_code == 404  # job endpoint off by default
    monkeypatch.setenv("PLANZ_JOBS_API", "1")
    run = client.post("/reminders/run", params={"today": "2027-04-11"}).json()["data"]
    assert run["sent"] >= 1 and run["channel"] == "log"
    again = client.post("/reminders/run", params={"today": "2027-04-11"}).json()["data"]
    assert again["sent"] == 0


def test_shift_date_preview_and_version_check(client):
    event = _create(client)
    r = client.post(f"/events/{event['id']}/shift-date", json={"new_date": "2027-05-02", "preview": True}).json()
    assert r["preview"] is True and r["changes"]
    assert client.get(f"/events/{event['id']}").json()["event"]["date"] == "2027-04-18"  # nothing saved
    stale = client.post(f"/events/{event['id']}/shift-date",
                        json={"new_date": "2027-05-02", "expected_version": event["version"] + 5})
    assert stale.status_code == 409
    ok = client.post(f"/events/{event['id']}/shift-date",
                     json={"new_date": "2027-05-02", "expected_version": event["version"]})
    assert ok.status_code == 200 and ok.json()["event"]["date"] == "2027-05-02"
    assert ok.json()["event"]["version"] == event["version"] + 1
