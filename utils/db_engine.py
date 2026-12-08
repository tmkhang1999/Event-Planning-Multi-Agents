"""SQLAlchemy engine settings for the PlanZ MySQL connection (used by utils/settings.py).

Kept apart from settings.py, which connects on import, so the settings can be read and tested without a database.

  PLANZ_DB_POOL_RECYCLE_S  seconds after which a pooled connection is replaced (default 1800). Keep it below
                           MySQL's wait_timeout (8 hours by default; proxies and managed MySQL are often shorter).
  PLANZ_DB_READ_ONLY       on (default) or off. On: every connection is set to read-only transactions, so a write
                           is refused by MySQL itself even if a check in the app missed it.
  PLANZ_SQL_TIMEOUT_S      seconds one SELECT may run (default 15, 0 = no limit): a heavy join the model wrote
                           cannot hold a connection for minutes.

These two are the last line, not the only one: the SQL guard refuses writes before they are sent, and the
database user should hold SELECT only. Each setting is tried on its own; one that the server refuses is logged
with the reason and shown by /healthcheck, and the connection is still used.
"""
import logging
import os
import threading

logger = logging.getLogger(__name__)

DEFAULT_POOL_RECYCLE_S = 1800
DEFAULT_SQL_TIMEOUT_S = 15
_OFF_WORDS = ("0", "off", "false", "no")
_ON_WORDS = ("", "1", "on", "true", "yes")

# What the newest connection reported, for /healthcheck: {setting: "applied" | "failed: <error type>"}
_lock = threading.Lock()
_last_session: dict = {}


def pool_recycle_s() -> int:
    raw = (os.getenv("PLANZ_DB_POOL_RECYCLE_S") or "").strip()
    if not raw:
        return DEFAULT_POOL_RECYCLE_S
    if not raw.isdigit() or int(raw) == 0:
        logger.error("PLANZ_DB_POOL_RECYCLE_S=%r is not a positive number of seconds; using %s", raw,
                     DEFAULT_POOL_RECYCLE_S)
        return DEFAULT_POOL_RECYCLE_S
    return int(raw)


def mysql_engine_args() -> dict:
    """pool_pre_ping: a connection MySQL closed while it sat idle (overnight, a database restart) is replaced
    before a query uses it; without it the first chat after a quiet period fails with 'MySQL server has gone
    away'. pool_recycle: connections are renewed before the server's idle timeout can close them."""
    return {"isolation_level": "READ_COMMITTED", "pool_pre_ping": True, "pool_recycle": pool_recycle_s()}


def read_only() -> bool:
    raw = (os.getenv("PLANZ_DB_READ_ONLY") or "").strip().lower()
    if raw in _OFF_WORDS:
        return False
    if raw not in _ON_WORDS:
        logger.error("PLANZ_DB_READ_ONLY=%r is not on or off; keeping the connection read-only", raw)
    return True


def sql_timeout_s() -> int:
    raw = (os.getenv("PLANZ_SQL_TIMEOUT_S") or "").strip()
    if not raw:
        return DEFAULT_SQL_TIMEOUT_S
    if not raw.isdigit():
        logger.error("PLANZ_SQL_TIMEOUT_S=%r is not a number of seconds; using %s", raw, DEFAULT_SQL_TIMEOUT_S)
        return DEFAULT_SQL_TIMEOUT_S
    return int(raw)


def session_statements() -> list:
    """[(setting, [statement, fallback statement, ...])] run on every new connection. MySQL and MariaDB name
    the time limit differently (milliseconds against seconds), so the second is tried when the first fails."""
    wanted = []
    if read_only():
        wanted.append(("read_only", ["SET SESSION TRANSACTION READ ONLY"]))
    seconds = sql_timeout_s()
    if seconds:
        wanted.append(("statement_timeout", [f"SET SESSION MAX_EXECUTION_TIME = {seconds * 1000}",
                                             f"SET SESSION max_statement_time = {seconds}"]))
    return wanted


def apply_session_settings(dbapi_connection) -> dict:
    """Run the session statements on one raw connection. Never raises: a refused setting must not take the
    chat down, but it is logged as an error because a protection is then missing."""
    outcome = {}
    try:
        cursor = dbapi_connection.cursor()
    except Exception as e:
        logger.error("Session settings not applied, no cursor: %s: %s", type(e).__name__, e)
        outcome = {name: f"failed: {type(e).__name__}" for name, _ in session_statements()}
    else:
        try:
            for name, statements in session_statements():
                reasons, error_type = [], ""
                for statement in statements:
                    try:
                        cursor.execute(statement)
                        outcome[name] = "applied"
                        break
                    except Exception as e:
                        error_type = type(e).__name__
                        reasons.append(f"{statement!r}: {error_type}: {e}")
                else:
                    # the error type only: /healthcheck is public and a driver message can name the host
                    outcome[name] = f"failed: {error_type}"
                    logger.error("Database session setting '%s' NOT applied, this protection is missing. %s",
                                 name, " | ".join(reasons))
        finally:
            try:
                cursor.close()
            except Exception as e:
                logger.warning("Cursor not closed after the session settings: %s: %s", type(e).__name__, e)
    with _lock:
        _last_session.clear()
        _last_session.update(outcome)
    return outcome


def protect(engine):
    """Apply the session settings to every connection the engine opens, from the first one on."""
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):
        apply_session_settings(dbapi_connection)

    return engine


def make_engine(url: str):
    """The engine for the PlanZ database: pool settings plus the read-only session and the time limit.
    The listener is attached before anything connects, so no connection is ever used without them."""
    from sqlalchemy import create_engine
    return protect(create_engine(url, **mysql_engine_args()))


def describe() -> dict:
    """For /healthcheck: what is asked for and what the newest connection answered (no host, no user)."""
    with _lock:
        last = dict(_last_session)
    return {"read_only": "on" if read_only() else "off", "statement_timeout_s": sql_timeout_s(),
            "last_connection": last or "no connection opened yet"}
