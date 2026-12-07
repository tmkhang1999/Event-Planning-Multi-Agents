"""One row per model step: what went in, what came out, which checks passed, and what the user did with it.

Traces are for error analysis, not monitoring: each week, sample 20-50 unreviewed rows, give each failing
one a short failure_type, count the types, and turn the common ones into failure-set cases and code checks.

Storage: a `traces` table in PLANZ_TRACE_DB (default: the state DB). PLANZ_TRACES=off turns recording off.
Recording never breaks a request: if SQLite is unusable the store disables itself and logs why.
Traces hold user text and event data, so keep the file as private as the state DB, and they are deleted
after PLANZ_TRACE_RETENTION_DAYS days (default 90; 0 keeps them for ever).

Each trace also carries the tokens and the estimated cost of the model calls made inside its span; llm.py
adds them, so the code that opens a span does not have to. User feedback on chat answers (thumbs up or down)
is kept in a `feedback` table in the same file and is not deleted with the traces.
"""
import contextvars
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, List

from modules.services.state_store import state_db_path

logger = logging.getLogger(__name__)

MAX_FIELD_CHARS = 20_000
DEFAULT_RETENTION_DAYS = 90
PRUNE_EVERY_S = 24 * 3600
RATINGS = ("up", "down")
OUTCOMES = ("confirmed", "rejected", "edited", "stale", "failed")
_SECRET = re.compile(r"sk-[A-Za-z0-9_*\-]+")
_COLUMNS = ("id", "created_at", "workflow", "step", "status", "model", "prompt_version", "subject_id",
            "latency_ms", "input", "output", "checks", "error", "outcome", "outcome_note", "outcome_at",
            "failure_type", "review_note", "reviewed_at", "prompt_tokens", "completion_tokens", "llm_calls",
            "cost_usd")
# Added after the first release: a DB made before them gets the columns on open.
_USAGE_COLUMNS = (("prompt_tokens", "INTEGER"), ("completion_tokens", "INTEGER"), ("llm_calls", "INTEGER"),
                  ("cost_usd", "REAL"))
_JSON_FIELDS = ("input", "output", "checks")


def prompt_version(*texts: str) -> str:
    """Short hash of the prompt text, so traces show which prompt produced them."""
    return hashlib.sha1("\n".join(texts).encode("utf-8")).hexdigest()[:10]


def _dump(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    text = _SECRET.sub("sk-***", text)
    if len(text) > MAX_FIELD_CHARS:
        # Keep it valid JSON: store the cut text as a string.
        text = json.dumps(text[:MAX_FIELD_CHARS] + "[cut]", ensure_ascii=False)
    return text


def retention_days() -> int:
    """Days a trace is kept; 0 = for ever. A value that is not a whole number is ignored with a logged reason."""
    raw = (os.getenv("PLANZ_TRACE_RETENTION_DAYS") or "").strip()
    if not raw:
        return DEFAULT_RETENTION_DAYS
    if not raw.isdigit():
        logger.error("PLANZ_TRACE_RETENTION_DAYS=%r is not a whole number of days; using %s", raw,
                     DEFAULT_RETENTION_DAYS)
        return DEFAULT_RETENTION_DAYS
    return int(raw)


class TraceStore:
    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = None
        self._last_prune = 0.0
        self.disabled_reason = None
        if os.getenv("PLANZ_TRACES", "on").lower() in ("off", "0", "false", "no"):
            self.disabled_reason = "PLANZ_TRACES is off"
            return
        self.path = path or os.getenv("PLANZ_TRACE_DB") or state_db_path()
        try:
            self._conn = sqlite3.connect(self.path, check_same_thread=False)
            with self._conn:
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS traces ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " created_at TEXT DEFAULT CURRENT_TIMESTAMP,"
                    " workflow TEXT NOT NULL, step TEXT NOT NULL, status TEXT NOT NULL,"
                    " model TEXT, prompt_version TEXT, subject_id TEXT, latency_ms INTEGER,"
                    " input TEXT, output TEXT, checks TEXT, error TEXT,"
                    " outcome TEXT, outcome_note TEXT, outcome_at TEXT,"
                    " failure_type TEXT, review_note TEXT, reviewed_at TEXT)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS traces_wf ON traces (workflow, created_at)")
                have = {row[1] for row in self._conn.execute("PRAGMA table_info(traces)")}
                for column, kind in _USAGE_COLUMNS:
                    if column not in have:
                        self._conn.execute(f"ALTER TABLE traces ADD COLUMN {column} {kind}")
        except sqlite3.Error as e:
            self.disabled_reason = f"cannot open {self.path}: {e}"
            self._conn = None
            logger.error("Trace store disabled (%s); requests continue without traces", self.disabled_reason)

    @property
    def enabled(self) -> bool:
        return self._conn is not None

    def record(self, workflow: str, step: str, *, input: Any, output: Any = None, checks: List[dict] | None = None,
               status: str | None = None, error: str | None = None, model: str | None = None,
               prompt_version: str | None = None, subject_id: str | None = None,
               latency_ms: int | None = None, usage: dict | None = None) -> int | None:
        """usage: {"prompt_tokens", "completion_tokens", "llm_calls", "cost_usd"} of the model calls in the step."""
        if not self.enabled:
            return None
        self._prune_if_due()
        checks = checks or []
        usage = usage or {}
        status = status or ("check_failed" if any(not c.get("passed") for c in checks) else "ok")
        try:
            with self._lock, self._conn:
                cur = self._conn.execute(
                    "INSERT INTO traces (workflow, step, status, model, prompt_version, subject_id, latency_ms,"
                    " input, output, checks, error, prompt_tokens, completion_tokens, llm_calls, cost_usd)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (workflow, step, status, model, prompt_version, subject_id, latency_ms,
                     _dump(input), _dump(output), _dump(checks), _SECRET.sub("sk-***", error) if error else None,
                     usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("llm_calls"),
                     usage.get("cost_usd")))
                return cur.lastrowid
        except sqlite3.Error as e:
            logger.error("Trace for %s/%s not saved: %s", workflow, step, e)
            return None

    def prune(self, days: int | None = None) -> int:
        """Delete traces older than `days` (default PLANZ_TRACE_RETENTION_DAYS); 0 keeps everything.
        Returns how many rows went. The file does not shrink, SQLite reuses the freed pages."""
        days = retention_days() if days is None else days
        if not self.enabled or days <= 0:
            return 0
        with self._lock, self._conn:
            gone = self._conn.execute("DELETE FROM traces WHERE created_at < datetime('now', ?)",
                                      (f"-{int(days)} days",)).rowcount
        if gone:
            logger.info("Deleted %s traces older than %s days", gone, days)
        return gone

    def _prune_if_due(self) -> None:
        """Once a day, on the way to recording a trace; a failure here must not lose the trace."""
        if time.time() - self._last_prune < PRUNE_EVERY_S:
            return
        self._last_prune = time.time()
        try:
            self.prune()
        except sqlite3.Error as e:
            logger.error("Old traces not deleted: %s", e)

    def set_outcome(self, trace_id: int | None, outcome: str, note: str | None = None) -> None:
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {OUTCOMES}, got '{outcome}'")
        if trace_id is None or not self.enabled:
            return
        with self._lock, self._conn:
            self._conn.execute("UPDATE traces SET outcome = ?, outcome_note = ?, outcome_at = CURRENT_TIMESTAMP"
                               " WHERE id = ?", (outcome, note, trace_id))

    def review(self, trace_id: int, failure_type: str, note: str | None = None) -> bool:
        """Label a trace during error analysis. failure_type 'ok' means reviewed, nothing wrong."""
        if not self.enabled:
            return False
        label = " ".join(failure_type.lower().split())
        if not label:
            raise ValueError("failure_type is empty; use 'ok' when nothing is wrong")
        with self._lock, self._conn:
            cur = self._conn.execute("UPDATE traces SET failure_type = ?, review_note = ?,"
                                     " reviewed_at = CURRENT_TIMESTAMP WHERE id = ?", (label, note, trace_id))
            return cur.rowcount > 0

    def _rows(self, sql: str, params=()) -> List[dict]:
        if not self.enabled:
            return []
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out = []
        for row in rows:
            t = dict(zip(_COLUMNS, row))
            for f in _JSON_FIELDS:
                try:
                    t[f] = json.loads(t[f]) if t[f] is not None else None
                except json.JSONDecodeError:
                    pass  # keep the raw text rather than hide the row
            out.append(t)
        return out

    def get(self, trace_id: int) -> dict | None:
        rows = self._rows(f"SELECT {', '.join(_COLUMNS)} FROM traces WHERE id = ?", (trace_id,))
        return rows[0] if rows else None

    def _where(self, workflow=None, outcome=None, status=None, reviewed=None):
        clauses, params = [], []
        for col, value in (("workflow", workflow), ("outcome", outcome), ("status", status)):
            if value is not None:
                clauses.append(f"{col} = ?")
                params.append(value)
        if reviewed is not None:
            clauses.append("reviewed_at IS NOT NULL" if reviewed else "reviewed_at IS NULL")
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def list(self, workflow: str | None = None, outcome: str | None = None, status: str | None = None,
             reviewed: bool | None = None, limit: int = 50) -> List[dict]:
        where, params = self._where(workflow, outcome, status, reviewed)
        return self._rows(f"SELECT {', '.join(_COLUMNS)} FROM traces{where} ORDER BY id DESC LIMIT ?",
                          (*params, limit))

    def sample(self, n: int = 30, workflow: str | None = None) -> List[dict]:
        """Random unreviewed traces for the weekly read-through."""
        where, params = self._where(workflow, reviewed=False)
        return self._rows(f"SELECT {', '.join(_COLUMNS)} FROM traces{where} ORDER BY RANDOM() LIMIT ?",
                          (*params, n))

    def last_id(self) -> int:
        """The newest trace id, 0 when there is none; with latest_id() it finds the trace a request made."""
        if not self.enabled:
            return 0
        with self._lock:
            return self._conn.execute("SELECT COALESCE(MAX(id), 0) FROM traces").fetchone()[0]

    def latest_id(self, workflow: str, subject_id: str | None, after_id: int = 0) -> int | None:
        """The newest trace of this subject (a conversation id) made after trace `after_id`."""
        if not self.enabled or not subject_id:
            return None
        with self._lock:
            row = self._conn.execute("SELECT MAX(id) FROM traces WHERE workflow = ? AND subject_id = ? AND id > ?",
                                     (workflow, subject_id, after_id)).fetchone()
        return row[0] if row else None

    def usage(self, days: int = 7) -> List[dict]:
        """Model calls, tokens and estimated cost per workflow and model over the last `days` days."""
        if not self.enabled:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT workflow, model, COUNT(*), COALESCE(SUM(llm_calls), 0), COALESCE(SUM(prompt_tokens), 0),"
                " COALESCE(SUM(completion_tokens), 0), SUM(cost_usd) FROM traces"
                " WHERE created_at >= datetime('now', ?) GROUP BY workflow, model ORDER BY workflow, model",
                (f"-{int(days)} days",)).fetchall()
        return [{"workflow": r[0], "model": r[1], "traces": r[2], "llm_calls": r[3], "prompt_tokens": r[4],
                 "completion_tokens": r[5], "cost_usd": round(r[6], 6) if r[6] is not None else None} for r in rows]

    def failure_counts(self, workflow: str | None = None) -> List[dict]:
        where, params = self._where(workflow, reviewed=True)
        if not self.enabled:
            return []
        with self._lock:
            rows = self._conn.execute(
                f"SELECT failure_type, COUNT(*) FROM traces{where} AND failure_type != 'ok'"
                " GROUP BY failure_type ORDER BY COUNT(*) DESC, failure_type", params).fetchall()
        return [{"failure_type": r[0], "count": r[1]} for r in rows]


_stores: dict = {}


def default_store() -> TraceStore:
    """One store per DB path; the path is read at call time so tests and settings can change it."""
    if os.getenv("PLANZ_TRACES", "on").lower() in ("off", "0", "false", "no"):
        return TraceStore()
    path = os.getenv("PLANZ_TRACE_DB") or state_db_path()
    if path not in _stores:
        _stores[path] = TraceStore(path)
    return _stores[path]


class Span:
    def __init__(self, step: str):
        self.step, self.output, self.checks, self.id = step, None, [], None
        self._usage_lock = threading.Lock()
        self._calls, self._prompt, self._completion, self._cost, self._unpriced = 0, 0, 0, 0.0, False

    def check(self, name: str, passed: bool, detail: str | None = None) -> None:
        self.checks.append({"name": name, "passed": bool(passed), **({"detail": detail} if detail else {})})

    def add_usage(self, prompt_tokens: int | None, completion_tokens: int | None, cost_usd: float | None) -> None:
        """One model call made inside this span. cost_usd None: the model has no price configured."""
        with self._usage_lock:
            self._calls += 1
            self._prompt += prompt_tokens or 0
            self._completion += completion_tokens or 0
            if cost_usd is None:
                self._unpriced = True
            else:
                self._cost += cost_usd

    @property
    def usage(self) -> dict | None:
        """None when the span made no model call. The cost is None as soon as one call had no price:
        a partial sum would look like the whole cost."""
        if not self._calls:
            return None
        return {"llm_calls": self._calls, "prompt_tokens": self._prompt, "completion_tokens": self._completion,
                "cost_usd": None if self._unpriced else round(self._cost, 8)}


_current_span = contextvars.ContextVar("planz_trace_span", default=None)


def current_span() -> Span | None:
    """The span the calling code is inside, if any; llm.py adds token usage to it."""
    return _current_span.get()


@contextmanager
def traced(workflow: str, step: str, input: Any, *, store: TraceStore | None = None, model: str | None = None,
           prompt: str | None = None, subject_id: str | None = None):
    """Record one step. Set span.output and call span.check(); span.step may be changed inside.
    An exception is recorded as status 'error' and re-raised."""
    span, start = Span(step), time.perf_counter()
    store = store or default_store()
    kwargs = dict(input=input, model=model, prompt_version=prompt_version(prompt) if prompt else None,
                  subject_id=subject_id)
    # A span inside a span takes the model calls made inside it; when it ends the outer span is current again.
    token = _current_span.set(span)
    try:
        try:
            yield span
        finally:
            _current_span.reset(token)
    except Exception as e:
        span.id = store.record(workflow, span.step, output=span.output, checks=span.checks, status="error",
                               error=f"{type(e).__name__}: {e}", usage=span.usage,
                               latency_ms=int((time.perf_counter() - start) * 1000), **kwargs)
        raise
    span.id = store.record(workflow, span.step, output=span.output, checks=span.checks, usage=span.usage,
                           latency_ms=int((time.perf_counter() - start) * 1000), **kwargs)


def model_name(llm) -> str | None:
    return getattr(llm, "model_name", None) or getattr(llm, "model", None)


class FeedbackStore:
    """Thumbs up or down on a chat answer, against the conversation and, when known, the trace of the turn.
    Kept in the trace DB file but not deleted with old traces. Unlike a trace, feedback that cannot be
    saved is an error the caller hears about."""

    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self.path = path or os.getenv("PLANZ_TRACE_DB") or state_db_path()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        with self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS feedback ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " created_at TEXT DEFAULT CURRENT_TIMESTAMP,"
                " conversation_id TEXT, trace_id INTEGER, rating TEXT NOT NULL, comment TEXT,"
                " project_id TEXT, user_id TEXT)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS feedback_conv ON feedback (conversation_id)")

    def add(self, rating: str, *, conversation_id: str | None = None, trace_id: int | None = None,
            comment: str | None = None, project_id=None, user_id=None) -> int:
        if rating not in RATINGS:
            raise ValueError(f"rating must be one of {RATINGS}, got '{rating}'")
        if conversation_id is None and trace_id is None:
            raise ValueError("feedback needs a conversation_id or a trace_id")
        comment = _SECRET.sub("sk-***", comment.strip()) if comment and comment.strip() else None
        with self._lock, self._conn:
            return self._conn.execute(
                "INSERT INTO feedback (conversation_id, trace_id, rating, comment, project_id, user_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, trace_id, rating, comment,
                 None if project_id is None else str(project_id), None if user_id is None else str(user_id))
            ).lastrowid

    def list(self, rating: str | None = None, conversation_id: str | None = None, limit: int = 50) -> List[dict]:
        clauses, params = [], []
        for column, value in (("rating", rating), ("conversation_id", conversation_id)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        columns = ("id", "created_at", "conversation_id", "trace_id", "rating", "comment", "project_id", "user_id")
        with self._lock:
            rows = self._conn.execute(f"SELECT {', '.join(columns)} FROM feedback{where} ORDER BY id DESC LIMIT ?",
                                      (*params, limit)).fetchall()
        return [dict(zip(columns, row)) for row in rows]

    def counts(self) -> dict:
        with self._lock:
            rows = self._conn.execute("SELECT rating, COUNT(*) FROM feedback GROUP BY rating").fetchall()
        return {**{r: 0 for r in RATINGS}, **dict(rows)}


_feedback_stores: dict = {}


def default_feedback_store() -> FeedbackStore:
    """One store per DB path, like default_store(). Raises sqlite3.Error when the file cannot be opened."""
    path = os.getenv("PLANZ_TRACE_DB") or state_db_path()
    if path not in _feedback_stores:
        _feedback_stores[path] = FeedbackStore(path)
    return _feedback_stores[path]
