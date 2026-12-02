"""One row per model step: what went in, what came out, which checks passed, and what the user did with it.

Traces are for error analysis, not monitoring: each week, sample 20-50 unreviewed rows, give each failing
one a short failure_type, count the types, and turn the common ones into failure-set cases and code checks.

Storage: a `traces` table in PLANZ_TRACE_DB (default: the state DB). PLANZ_TRACES=off turns recording off.
Recording never breaks a request: if SQLite is unusable the store disables itself and logs why.
Traces hold user text and event data, so keep the file as private as the state DB.
"""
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
OUTCOMES = ("confirmed", "rejected", "edited", "stale", "failed")
_SECRET = re.compile(r"sk-[A-Za-z0-9_*\-]+")
_COLUMNS = ("id", "created_at", "workflow", "step", "status", "model", "prompt_version", "subject_id",
            "latency_ms", "input", "output", "checks", "error", "outcome", "outcome_note", "outcome_at",
            "failure_type", "review_note", "reviewed_at")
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


class TraceStore:
    def __init__(self, path: str | None = None):
        self._lock = threading.Lock()
        self._conn = None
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
               latency_ms: int | None = None) -> int | None:
        if not self.enabled:
            return None
        checks = checks or []
        status = status or ("check_failed" if any(not c.get("passed") for c in checks) else "ok")
        try:
            with self._lock, self._conn:
                cur = self._conn.execute(
                    "INSERT INTO traces (workflow, step, status, model, prompt_version, subject_id, latency_ms,"
                    " input, output, checks, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (workflow, step, status, model, prompt_version, subject_id, latency_ms,
                     _dump(input), _dump(output), _dump(checks), _SECRET.sub("sk-***", error) if error else None))
                return cur.lastrowid
        except sqlite3.Error as e:
            logger.error("Trace for %s/%s not saved: %s", workflow, step, e)
            return None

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

    def check(self, name: str, passed: bool, detail: str | None = None) -> None:
        self.checks.append({"name": name, "passed": bool(passed), **({"detail": detail} if detail else {})})


@contextmanager
def traced(workflow: str, step: str, input: Any, *, store: TraceStore | None = None, model: str | None = None,
           prompt: str | None = None, subject_id: str | None = None):
    """Record one step. Set span.output and call span.check(); span.step may be changed inside.
    An exception is recorded as status 'error' and re-raised."""
    span, start = Span(step), time.perf_counter()
    store = store or default_store()
    kwargs = dict(input=input, model=model, prompt_version=prompt_version(prompt) if prompt else None,
                  subject_id=subject_id)
    try:
        yield span
    except Exception as e:
        span.id = store.record(workflow, span.step, output=span.output, checks=span.checks, status="error",
                               error=f"{type(e).__name__}: {e}",
                               latency_ms=int((time.perf_counter() - start) * 1000), **kwargs)
        raise
    span.id = store.record(workflow, span.step, output=span.output, checks=span.checks,
                           latency_ms=int((time.perf_counter() - start) * 1000), **kwargs)


def model_name(llm) -> str | None:
    return getattr(llm, "model_name", None) or getattr(llm, "model", None)
