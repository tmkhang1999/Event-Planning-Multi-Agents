"""Share links: family, volunteers or a client open the event without an account.

A link is a bearer secret. The token is shown once when the link is made; only its SHA-256 is stored, so a
copy of the database does not give access. Roles: 'viewer' reads; 'helper' also claims open tasks and moves
the tasks it claimed. Money is hidden unless the link was made with include_money. Unknown, revoked and
expired tokens all look the same to the caller (not found).
"""
import hashlib
import logging
import secrets
import threading
from datetime import date, timedelta
from typing import Literal

from modules.services.event_model import Event, new_id
from modules.services.state_store import _connect, state_db_path

logger = logging.getLogger(__name__)

Role = Literal["viewer", "helper"]
DAYS_AFTER_EVENT = 14  # links keep working for settling up after the event


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ShareLinkStore:
    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = _connect(path or state_db_path())
        with self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS share_links ("
                " id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, event_id TEXT NOT NULL,"
                " label TEXT NOT NULL, role TEXT NOT NULL, include_money INTEGER NOT NULL DEFAULT 0,"
                " expires_on TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, revoked_at TEXT)")

    def create(self, event_id: str, *, label: str, role: Role = "helper", include_money: bool = False,
               event_date: date | None = None, expires_on: date | None = None) -> tuple[dict, str]:
        """Returns (link, token). The token is not stored and cannot be shown again."""
        if role not in ("viewer", "helper"):
            raise ValueError(f"role must be 'viewer' or 'helper', got '{role}'")
        if expires_on is None:
            if event_date is None:
                raise ValueError("give expires_on or event_date")
            expires_on = event_date + timedelta(days=DAYS_AFTER_EVENT)
        token, link_id = secrets.token_urlsafe(24), new_id()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO share_links (id, token_hash, event_id, label, role, include_money, expires_on)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (link_id, _hash(token), event_id, label, role, int(include_money), expires_on.isoformat()))
        return self._get(link_id), token

    def _row(self, row) -> dict:
        return {"id": row[0], "event_id": row[1], "label": row[2], "role": row[3], "include_money": bool(row[4]),
                "expires_on": row[5], "created_at": row[6], "revoked_at": row[7]}

    _COLS = "id, event_id, label, role, include_money, expires_on, created_at, revoked_at"

    def _get(self, link_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(f"SELECT {self._COLS} FROM share_links WHERE id = ?", (link_id,)).fetchone()
        return self._row(row) if row else None

    def resolve(self, token: str, today: date | None = None) -> dict | None:
        """The link for a token, or None when unknown, revoked or expired (reason logged, not returned)."""
        with self._lock:
            row = self._conn.execute(f"SELECT {self._COLS} FROM share_links WHERE token_hash = ?",
                                     (_hash(token),)).fetchone()
        if not row:
            return None
        link = self._row(row)
        today = today or date.today()
        if link["revoked_at"]:
            logger.info("Share link %s used after it was revoked", link["id"])
            return None
        if date.fromisoformat(link["expires_on"]) < today:
            logger.info("Share link %s used after it expired on %s", link["id"], link["expires_on"])
            return None
        return link

    def list(self, event_id: str) -> list:
        with self._lock:
            rows = self._conn.execute(f"SELECT {self._COLS} FROM share_links WHERE event_id = ?"
                                      " ORDER BY created_at", (event_id,)).fetchall()
        return [self._row(r) for r in rows]

    def revoke(self, event_id: str, link_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("UPDATE share_links SET revoked_at = CURRENT_TIMESTAMP"
                                     " WHERE id = ? AND event_id = ? AND revoked_at IS NULL", (link_id, event_id))
            return cur.rowcount > 0


def claimable(task) -> bool:
    """Open tasks with no owner, or owned only by a role ('Nha gai'), can be claimed by a named person."""
    return task.status not in ("done", "skipped") and (task.owner is None or task.owner.kind == "role")


def guest_view(event: Event, link: dict) -> dict:
    """What a link holder sees: the plan and who does what; money only if the link allows it."""
    view = {
        "title": event.title, "date": event.date.isoformat(), "lunar_date": event.lunar_date,
        "link": {"label": link["label"], "role": link["role"]},
        "sub_events": [{"name": s.name, "date": s.date.isoformat() if s.date else None} for s in event.sub_events],
        "tasks": [{"id": t.id, "title": t.title, "due_date": t.due_date.isoformat() if t.due_date else None,
                   "status": t.status, "owner": t.owner.name if t.owner else None,
                   "mine": bool(t.owner and t.owner.link_id == link["id"]),
                   "claimable": link["role"] == "helper" and claimable(t)} for t in event.tasks],
    }
    if link.get("include_money"):
        view["money_lines"] = [{"title": m.title, "direction": m.direction, "planned": m.planned,
                                "actual": m.actual, "paid": m.paid,
                                "balance_due": m.balance_due.isoformat() if m.balance_due else None}
                               for m in event.money_lines]
    return view
