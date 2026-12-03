"""Persistent conversation state in one SQLite file, so plans and intake survive a restart.

Path: PLANZ_STATE_DB env var, default <repo>/app-data/state.sqlite. SQLite is enough for one
instance; several instances behind a load balancer need a shared store (Postgres checkpointer).
"""
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_DEFAULT_PATH = Path(__file__).resolve().parents[2] / "app-data" / "state.sqlite"


def state_db_path() -> str:
    path = Path(os.getenv("PLANZ_STATE_DB", str(_DEFAULT_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def _connect(path: str) -> sqlite3.Connection:
    # FastAPI runs sync handlers in a thread pool, so the connection is shared across threads.
    return sqlite3.connect(path, check_same_thread=False)


def make_checkpointer(path: str | None = None):
    """SqliteSaver for LangGraph; falls back to MemorySaver with a logged reason if it cannot start."""
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
        db = path or state_db_path()
        saver = SqliteSaver(_connect(db))
        logger.info("Plan state is persisted in %s", db)
        return saver
    except Exception as e:  # missing package, read-only disk, bad path
        from langgraph.checkpoint.memory import MemorySaver
        logger.error("SqliteSaver unavailable (%s); plan state falls back to memory and is lost on restart", e)
        return MemorySaver()


class IntakeStore:
    """Event details gathered by /try, per conversation, merged turn by turn."""

    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = None
        self._memory: dict[str, dict] = {}
        try:
            self._conn = _connect(path or state_db_path())
            with self._conn:
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS intake ("
                    " conversation_id TEXT PRIMARY KEY,"
                    " details TEXT NOT NULL,"
                    " updated_at TEXT DEFAULT CURRENT_TIMESTAMP)"
                )
        except sqlite3.Error as e:
            logger.error("IntakeStore cannot open SQLite (%s); intake falls back to memory", e)
            self._conn = None

    def load(self, conversation_id: str | None) -> dict:
        if not conversation_id:
            return {}
        with self._lock:
            if self._conn is None:
                return dict(self._memory.get(conversation_id, {}))
            row = self._conn.execute(
                "SELECT details FROM intake WHERE conversation_id = ?", (conversation_id,)
            ).fetchone()
        if not row:
            return {}
        try:
            return json.loads(row[0])
        except json.JSONDecodeError as e:
            logger.error("Stored intake for %s is not valid JSON (%s); starting fresh", conversation_id, e)
            return {}

    def save(self, conversation_id: str | None, details: dict) -> None:
        if not conversation_id:
            return
        with self._lock:
            if self._conn is None:
                self._memory[conversation_id] = dict(details)
                return
            with self._conn:
                self._conn.execute(
                    "INSERT INTO intake (conversation_id, details, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)"
                    " ON CONFLICT(conversation_id) DO UPDATE SET details = excluded.details,"
                    " updated_at = CURRENT_TIMESTAMP",
                    (conversation_id, json.dumps(details, ensure_ascii=False)),
                )


def merge_details(previous: dict | None, new: dict | None) -> dict:
    """New non-empty values win; values the user gave earlier are kept when the new turn says nothing."""
    merged = dict(previous or {})
    for key, value in (new or {}).items():
        if value is None or (isinstance(value, str) and not value.strip()):
            merged.setdefault(key, None)
        else:
            merged[key] = value
    return merged


class EventStore:
    """Events from templates, one JSON document per event. Enough for one instance and a pilot; a
    relational schema (tasks and money lines as rows) is the step after, once the model settles."""

    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = _connect(path or state_db_path())
        with self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                " id TEXT PRIMARY KEY,"
                " workspace_id TEXT NOT NULL,"
                " data TEXT NOT NULL,"
                " updated_at TEXT DEFAULT CURRENT_TIMESTAMP)"
            )

    def save(self, event) -> None:
        from datetime import datetime
        event.updated_at = datetime.now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO events (id, workspace_id, data, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)"
                " ON CONFLICT(id) DO UPDATE SET data = excluded.data, workspace_id = excluded.workspace_id,"
                " updated_at = CURRENT_TIMESTAMP",
                (event.id, event.workspace_id, event.model_dump_json()),
            )

    def load(self, event_id: str):
        from modules.services.event_model import Event
        with self._lock:
            row = self._conn.execute("SELECT data FROM events WHERE id = ?", (event_id,)).fetchone()
        return Event.model_validate_json(row[0]) if row else None

    def list(self, workspace_id: str) -> list:
        from modules.services.event_model import Event
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM events WHERE workspace_id = ? ORDER BY updated_at DESC", (workspace_id,)
            ).fetchall()
        return [Event.model_validate_json(r[0]) for r in rows]

    def list_all(self) -> list:
        """Every event, for jobs such as reminders. A row that no longer parses is skipped and logged."""
        from modules.services.event_model import Event
        with self._lock:
            rows = self._conn.execute("SELECT id, data FROM events").fetchall()
        events = []
        for event_id, data in rows:
            try:
                events.append(Event.model_validate_json(data))
            except ValueError as e:
                logger.error("Event %s skipped by list_all: %s", event_id, e)
        return events


class ProposalStore:
    """Command-bar proposals waiting for a yes. Each keeps the event version it was made against, so a
    proposal made before someone else changed the event is refused instead of applied to stale data."""

    TTL_HOURS = 24

    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = _connect(path or state_db_path())
        with self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS proposals ("
                " id TEXT PRIMARY KEY,"
                " event_id TEXT NOT NULL,"
                " event_version INTEGER NOT NULL,"
                " text TEXT NOT NULL,"
                " data TEXT NOT NULL,"
                " status TEXT NOT NULL DEFAULT 'pending',"
                " created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
            )

    def add(self, proposal_id: str, event_id: str, event_version: int, text: str, option: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO proposals (id, event_id, event_version, text, data) VALUES (?, ?, ?, ?, ?)",
                (proposal_id, event_id, event_version, text, json.dumps(option, ensure_ascii=False)),
            )

    def get(self, proposal_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, event_id, event_version, text, data, status,"
                " (julianday('now') - julianday(created_at)) * 24 FROM proposals WHERE id = ?",
                (proposal_id,),
            ).fetchone()
        if not row:
            return None
        status = row[5]
        if status == "pending" and row[6] > self.TTL_HOURS:
            status = "expired"
        return {"id": row[0], "event_id": row[1], "event_version": row[2], "text": row[3],
                "option": json.loads(row[4]), "status": status}

    def set_status(self, proposal_id: str, status: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE proposals SET status = ? WHERE id = ?", (status, proposal_id))

    def close_siblings(self, proposal_id: str, event_id: str, text: str) -> None:
        """Once one option is confirmed, the other readings of the same text are no longer valid."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE proposals SET status = 'superseded' WHERE event_id = ? AND text = ? AND id != ?"
                " AND status = 'pending'", (event_id, text, proposal_id))
