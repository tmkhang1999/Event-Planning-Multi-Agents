"""Where the app's log files go.

  PLANZ_LOG_DIR  a directory for log files, or 'stdout' to print them instead. docker-compose sets it to
                 /app/logs, the mounted volume, so the SQL agent's log survives the container. Unset: files
                 stay in the working directory, as before.

If the directory cannot be created or written, the log goes to stdout and the reason is logged.
"""
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

logger = logging.getLogger(__name__)


def log_dir() -> str | None:
    """None: leave files where they are. 'stdout': print. Otherwise an absolute directory path."""
    raw = (os.getenv("PLANZ_LOG_DIR") or "").strip()
    if not raw:
        return None
    return "stdout" if raw.lower() == "stdout" else os.path.abspath(raw)


def _stdout_handler(old: logging.Handler) -> logging.Handler:
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(old.level)
    handler.setFormatter(old.formatter)
    return handler


def move_file_logs(target_logger: logging.Logger) -> str | None:
    """Point the logger's file handlers at PLANZ_LOG_DIR. Returns where they write now, None if nothing changed.

    The SQL agent opens 'sql_agent.log' in the working directory when it is built; in the container that is
    the image's own filesystem, lost on every redeploy. This is called right after the agent is built."""
    target = log_dir()
    if target is None:
        return None
    for old in [h for h in target_logger.handlers if isinstance(h, logging.FileHandler)]:
        old_path = old.baseFilename
        if target != "stdout" and os.path.dirname(old_path) == target:
            continue  # already there
        new = None
        if target != "stdout":
            try:
                os.makedirs(target, exist_ok=True)
                new = RotatingFileHandler(os.path.join(target, os.path.basename(old_path)),
                                          maxBytes=getattr(old, "maxBytes", 10 * 1024 * 1024),
                                          backupCount=getattr(old, "backupCount", 5), encoding="utf-8")
                new.setLevel(old.level)
                new.setFormatter(old.formatter)
            except OSError as e:  # read-only mount, a volume owned by another user
                logger.error("Log directory %s cannot be used (%s); %s goes to stdout instead", target, e,
                             os.path.basename(old_path))
        if new is None:
            new = _stdout_handler(old)
        target_logger.removeHandler(old)
        old.close()
        target_logger.addHandler(new)
        try:  # the file the old handler made on opening; keep it if it already holds log lines
            if os.path.getsize(old_path) == 0:
                os.remove(old_path)
        except OSError:
            pass
    return target
