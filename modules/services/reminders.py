"""Reminders and the daily digest, computed in code from absolute due dates.

A reminder fires 7, 3 and 1 days before a due date and on the day itself, for open tasks and unpaid deposits
or balances. Each reminder has a stable key, and the outbox records what was sent, so running the job twice
a day never sends twice; a failed send is kept with its error and retried on the next run.

Channels: only LogSender is built (it writes to the log). Email, push or Zalo need a sender with the same
send(item) -> (ok, error) shape; none is wired up yet.
"""
import logging
import threading
from datetime import date
from typing import Iterable, List

from modules.services.event_model import Event
from modules.services.event_ops import vnd
from modules.services.state_store import _connect, state_db_path
from utils.vn_parsing import normalize_text

logger = logging.getLogger(__name__)

REMINDER_DAYS = (7, 3, 1, 0)


def _owner(o) -> dict | None:
    return {"kind": o.kind, "name": o.name, "link_id": o.link_id} if o else None


def due_items(event: Event, today: date) -> List[dict]:
    """Every open task and unpaid payment that has a due date, soonest first."""
    items = []
    for t in event.tasks:
        if t.due_date and t.status not in ("done", "skipped"):
            items.append({"kind": "task", "item_id": t.id, "title": t.title, "due": t.due_date,
                          "owner": _owner(t.owner), "amount": None})
    for m in event.money_lines:
        if m.direction != "out":
            continue
        if m.paid == "unpaid" and m.deposit and m.deposit_due:
            items.append({"kind": "deposit", "item_id": m.id, "title": m.title, "due": m.deposit_due,
                          "owner": None, "amount": m.deposit})
        if m.paid != "paid" and m.balance_due:
            remaining = max((m.planned or 0) - (m.actual or 0), 0) or None
            items.append({"kind": "balance", "item_id": m.id, "title": m.title, "due": m.balance_due,
                          "owner": None, "amount": remaining})
    for i in items:
        i["event_id"], i["event_title"] = event.id, event.title
        i["days_left"] = (i["due"] - today).days
        i["due_date"] = i.pop("due").isoformat()
        i["text"] = _text(i)
    return sorted(items, key=lambda i: (i["due_date"], i["kind"], i["title"]))


def _text(i: dict) -> str:
    what = {"task": f"'{i['title']}'", "deposit": f"dat coc '{i['title']}' {vnd(i['amount'])}",
            "balance": f"thanh toan '{i['title']}' {vnd(i['amount'])}"}[i["kind"]]
    d = i["days_left"]
    when = "Hom nay den han" if d == 0 else (f"Qua han {-d} ngay" if d < 0 else f"Con {d} ngay")
    return f"{when}: {what} (han {i['due_date']}, {i['event_title']})"


def reminders_for(event: Event, today: date) -> List[dict]:
    out = []
    for i in due_items(event, today):
        if i["days_left"] in REMINDER_DAYS:
            i["key"] = f"{event.id}:{i['kind']}:{i['item_id']}:{i['due_date']}:{i['days_left']}"
            out.append(i)
    return out


def digest(event: Event, today: date, owner: str | None = None) -> dict:
    """Overdue, due today and due in the next 7 days; owner filters by owner name (accents ignored)."""
    items = due_items(event, today)
    if owner:
        who = normalize_text(owner).strip()
        items = [i for i in items if i["owner"] and normalize_text(i["owner"]["name"]).strip() == who]
    return {"owner": owner, "today_date": today.isoformat(),
            "overdue": [i for i in items if i["days_left"] < 0],
            "today": [i for i in items if i["days_left"] == 0],
            "next_7_days": [i for i in items if 1 <= i["days_left"] <= 7]}


class LogSender:
    """Writes reminders to the log. Stands in until a real channel (email, push, Zalo) is wired up."""
    channel = "log"

    def send(self, item: dict) -> tuple[bool, str | None]:
        who = item["owner"]["name"] if item["owner"] else "event owner"
        logger.info("Reminder for %s: %s", who, item["text"])
        return True, None


class ReminderOutbox:
    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = _connect(path or state_db_path())
        with self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS reminder_outbox ("
                " key TEXT PRIMARY KEY, event_id TEXT NOT NULL, owner TEXT, channel TEXT, text TEXT,"
                " status TEXT NOT NULL, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,"
                " created_at TEXT DEFAULT CURRENT_TIMESTAMP, sent_at TEXT)")

    def status(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT status FROM reminder_outbox WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def record(self, item: dict, channel: str, ok: bool, error: str | None) -> None:
        owner = item["owner"]["name"] if item["owner"] else None
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO reminder_outbox (key, event_id, owner, channel, text, status, error, attempts, sent_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1, CASE WHEN ? THEN CURRENT_TIMESTAMP END)"
                " ON CONFLICT(key) DO UPDATE SET status = excluded.status, error = excluded.error,"
                " channel = excluded.channel, attempts = attempts + 1, sent_at = excluded.sent_at",
                (item["key"], item["event_id"], owner, channel, item["text"], "sent" if ok else "failed", error,
                 1 if ok else 0))

    def list(self, status: str | None = None, limit: int = 100) -> List[dict]:
        sql = "SELECT key, event_id, owner, channel, text, status, error, attempts, sent_at FROM reminder_outbox"
        params = ()
        if status:
            sql, params = sql + " WHERE status = ?", (status,)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*params, limit)).fetchall()
        cols = ("key", "event_id", "owner", "channel", "text", "status", "error", "attempts", "sent_at")
        return [dict(zip(cols, r)) for r in rows]


def run_reminders(events: Iterable[Event], today: date, outbox: ReminderOutbox, sender=None) -> dict:
    """Send today's reminders once each. A sender error is recorded, never raised."""
    sender = sender or LogSender()
    summary = {"channel": sender.channel, "sent": 0, "failed": 0, "already_sent": 0}
    for event in events:
        for item in reminders_for(event, today):
            if outbox.status(item["key"]) == "sent":
                summary["already_sent"] += 1
                continue
            try:
                ok, error = sender.send(item)
            except Exception as e:  # a broken channel must not stop the other reminders
                ok, error = False, f"{type(e).__name__}: {e}"
            if not ok:
                logger.error("Reminder %s not sent: %s", item["key"], error)
            outbox.record(item, sender.channel, ok, error)
            summary["sent" if ok else "failed"] += 1
    return summary
