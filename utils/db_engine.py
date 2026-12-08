"""SQLAlchemy engine settings for the PlanZ MySQL connection (used by utils/settings.py).

Kept apart from settings.py, which connects on import, so the settings can be read and tested without a database.

  PLANZ_DB_POOL_RECYCLE_S  seconds after which a pooled connection is replaced (default 1800). Keep it below
                           MySQL's wait_timeout (8 hours by default; proxies and managed MySQL are often shorter).
"""
import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_POOL_RECYCLE_S = 1800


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
