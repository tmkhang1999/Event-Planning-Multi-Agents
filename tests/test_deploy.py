"""Deploy settings that are easy to break without noticing: the image build, the health check, where the
SQL agent's log goes and how the MySQL pool is set up."""
import ast
import json
import logging
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest
import yaml

from modules.services import log_files
from utils import db_engine

ROOT = Path(__file__).resolve().parents[1]


def _compose():
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


# ---------- image ----------

def test_the_image_installs_the_same_lock_file_as_ci():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    installs = [line for line in dockerfile.splitlines() if "pip install" in line and "-r " in line]
    assert len(installs) == 1 and "requirements-lock.txt" in installs[0] and "--no-deps" in installs[0]
    assert "COPY requirements-lock.txt" in dockerfile
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "pip install --no-deps -r requirements-lock.txt" in workflow


def test_compose_makes_the_deployer_choose_the_auth_mode_and_passes_every_auth_setting():
    """A server must not come up open because a line was forgotten, and a setting the code reads must reach it."""
    env = _compose()["services"]["ai-app"]["environment"]
    assert env["PLANZ_AUTH_MODE"].startswith("${PLANZ_AUTH_MODE:?") and "enforce" in env["PLANZ_AUTH_MODE"]
    auth_source = (ROOT / "modules" / "services" / "auth.py").read_text(encoding="utf-8")
    read_by_auth = set(re.findall(r'getenv\("(PLANZ_[A-Z_]+)"\)', auth_source))
    assert {"PLANZ_API_KEYS", "PLANZ_AUTH_SECRET", "PLANZ_AUTH_MODE"} <= read_by_auth
    assert read_by_auth - set(env) == set()
    for name in ("PLANZ_DB_READ_ONLY", "PLANZ_SQL_TIMEOUT_S", "PLANZ_SERVICE_RATE_LIMIT_PER_MIN",
                 "PLANZ_CHAT_HISTORY_DAYS"):
        assert name in env, name


def test_the_app_image_tag_is_named_not_latest():
    image = _compose()["services"]["ai-app"]["image"]
    assert image.startswith("tmkhang1999/planz-ai-server:${PLANZ_IMAGE_TAG:?")
    assert ":latest" not in image


# ---------- health check ----------

def _health_command():
    test = _compose()["services"]["ai-app"]["healthcheck"]["test"]
    assert test[:3] == ["CMD", "python", "-c"] and "curl" not in " ".join(test)
    return test[3]


class _Health(BaseHTTPRequestHandler):
    status = 200

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(self.status if self.path == "/healthcheck" else 404)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


@pytest.mark.parametrize("status,healthy", [(200, True), (500, False), (503, False)])
def test_the_health_check_runs_on_plain_python_and_follows_the_status(status, healthy):
    """The command from docker-compose.yml itself, pointed at a local server instead of port 8000."""
    handler = type("Handler", (_Health,), {"status": status})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code = _health_command().replace("127.0.0.1:8000", f"127.0.0.1:{server.server_port}")
        assert code != _health_command()
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=30)
        assert (result.returncode == 0) is healthy
    finally:
        server.shutdown()
        server.server_close()


def test_the_health_check_fails_when_nothing_listens():
    code = _health_command().replace("127.0.0.1:8000", "127.0.0.1:9")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=30).returncode != 0


# ---------- log files ----------

@pytest.fixture
def agent_logger(tmp_path):
    """A logger set up the way the SQL agent sets its own: a rotating file in the working directory."""
    logger = logging.getLogger(f"test.sql_agent.{tmp_path.name}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    cwd_file = tmp_path / "cwd" / "sql_agent.log"
    cwd_file.parent.mkdir()
    handler = RotatingFileHandler(str(cwd_file), maxBytes=1024, backupCount=2)
    handler.setFormatter(logging.Formatter("%(levelname)s - %(message)s"))
    logger.addHandler(handler)
    yield logger, cwd_file
    for h in list(logger.handlers):
        h.close()
        logger.removeHandler(h)


def test_without_the_setting_the_log_stays_where_it_was(agent_logger, monkeypatch):
    logger, cwd_file = agent_logger
    monkeypatch.delenv("PLANZ_LOG_DIR", raising=False)
    before = list(logger.handlers)
    assert log_files.move_file_logs(logger) is None and logger.handlers == before


def test_the_log_moves_to_the_log_directory(agent_logger, monkeypatch, tmp_path):
    logger, cwd_file = agent_logger
    target = tmp_path / "logs" / "nested"
    monkeypatch.setenv("PLANZ_LOG_DIR", str(target))
    assert log_files.move_file_logs(logger) == str(target)
    logger.info("1. Resolved question")
    for h in logger.handlers:
        h.flush()
    moved = target / "sql_agent.log"
    assert moved.read_text(encoding="utf-8") == "INFO - 1. Resolved question\n"
    assert not cwd_file.exists()  # the empty file the old handler opened is gone
    files = lambda: [h for h in logger.handlers if isinstance(h, logging.FileHandler)]  # pytest adds its own
    (handler,) = files()
    assert (handler.maxBytes, handler.backupCount) == (1024, 2)  # rotation settings are kept
    assert log_files.move_file_logs(logger) == str(target) and files() == [handler]  # already there


def test_lines_already_written_are_not_deleted(agent_logger, monkeypatch, tmp_path):
    logger, cwd_file = agent_logger
    logger.info("written before the move")
    monkeypatch.setenv("PLANZ_LOG_DIR", str(tmp_path / "logs"))
    log_files.move_file_logs(logger)
    assert "written before the move" in cwd_file.read_text(encoding="utf-8")


def test_stdout_setting_prints_the_log(agent_logger, monkeypatch, capsys):
    logger, cwd_file = agent_logger
    monkeypatch.setenv("PLANZ_LOG_DIR", "STDOUT")
    assert log_files.move_file_logs(logger) == "stdout"
    logger.info("to the console")
    assert "INFO - to the console" in capsys.readouterr().out and not cwd_file.exists()


def test_an_unusable_directory_falls_back_to_stdout_and_says_why(agent_logger, monkeypatch, tmp_path, caplog, capsys):
    logger, _ = agent_logger
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("a file where the directory should be", encoding="utf-8")
    monkeypatch.setenv("PLANZ_LOG_DIR", str(blocker / "logs"))
    with caplog.at_level(logging.ERROR, logger="modules.services.log_files"):
        log_files.move_file_logs(logger)
    assert "cannot be used" in caplog.text and "stdout" in caplog.text
    logger.info("still logged")
    assert "still logged" in capsys.readouterr().out


def test_the_chat_chain_moves_the_agent_log_and_compose_mounts_the_directory():
    source = (ROOT / "modules" / "services" / "chain" / "base_chain.py").read_text(encoding="utf-8")
    assert "move_file_logs(self.agent.logger)" in source
    app = _compose()["services"]["ai-app"]
    assert "./app-logs:/app/logs" in app["volumes"]
    assert app["environment"]["PLANZ_LOG_DIR"] == "${PLANZ_LOG_DIR:-/app/logs}"


# ---------- MySQL pool ----------

def test_the_mysql_pool_checks_connections_and_recycles_them(monkeypatch, caplog):
    monkeypatch.delenv("PLANZ_DB_POOL_RECYCLE_S", raising=False)
    assert db_engine.mysql_engine_args() == {"isolation_level": "READ_COMMITTED", "pool_pre_ping": True,
                                             "pool_recycle": 1800}
    monkeypatch.setenv("PLANZ_DB_POOL_RECYCLE_S", "300")
    assert db_engine.mysql_engine_args()["pool_recycle"] == 300
    with caplog.at_level(logging.ERROR):
        for bad in ("soon", "0", "-5"):
            monkeypatch.setenv("PLANZ_DB_POOL_RECYCLE_S", bad)
            assert db_engine.mysql_engine_args()["pool_recycle"] == 1800
    assert "'soon'" in caplog.text


def test_sqlalchemy_accepts_the_pool_settings():
    from sqlalchemy import create_engine
    args = {k: v for k, v in db_engine.mysql_engine_args().items() if k != "isolation_level"}  # SQLite has no READ COMMITTED
    engine = create_engine("sqlite://", **args)
    assert engine.pool._pre_ping is True and engine.pool._recycle == 1800
    engine.dispose()


def test_settings_builds_the_engine_with_those_settings():
    """settings.py connects to MySQL on import, so it is read, not imported."""
    tree = ast.parse((ROOT / "utils" / "settings.py").read_text(encoding="utf-8"))
    names = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    # the engine comes from make_engine, which attaches the session settings before anything connects;
    # from_uri would connect first
    assert "make_engine" in names
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "from_uri"]


# ---------- read-only session and time limit ----------

class _Cursor:
    def __init__(self, refuse=()):
        self.ran, self.refuse, self.closed = [], refuse, False

    def execute(self, statement):
        if any(word in statement for word in self.refuse):
            raise RuntimeError("(1193, 'Unknown system variable') on db-host.internal")
        self.ran.append(statement)

    def close(self):
        self.closed = True


class _Connection:
    def __init__(self, refuse=()):
        self.made = _Cursor(refuse)

    def cursor(self):
        return self.made


def test_every_connection_is_set_read_only_with_a_time_limit(monkeypatch):
    monkeypatch.delenv("PLANZ_DB_READ_ONLY", raising=False)
    monkeypatch.delenv("PLANZ_SQL_TIMEOUT_S", raising=False)
    con = _Connection()
    assert db_engine.apply_session_settings(con) == {"read_only": "applied", "statement_timeout": "applied"}
    assert con.made.ran == ["SET SESSION TRANSACTION READ ONLY", "SET SESSION MAX_EXECUTION_TIME = 15000"]
    assert con.made.closed
    assert db_engine.describe() == {"read_only": "on", "statement_timeout_s": 15,
                                    "last_connection": {"read_only": "applied", "statement_timeout": "applied"}}


def test_mariadb_gets_its_own_time_limit_statement(monkeypatch):
    monkeypatch.setenv("PLANZ_SQL_TIMEOUT_S", "8")
    con = _Connection(refuse=("MAX_EXECUTION_TIME",))
    assert db_engine.apply_session_settings(con)["statement_timeout"] == "applied"
    assert con.made.ran[-1] == "SET SESSION max_statement_time = 8"


def test_a_refused_session_setting_is_reported_and_the_connection_is_kept(monkeypatch, caplog):
    monkeypatch.delenv("PLANZ_DB_READ_ONLY", raising=False)
    monkeypatch.delenv("PLANZ_SQL_TIMEOUT_S", raising=False)
    con = _Connection(refuse=("READ ONLY",))
    with caplog.at_level(logging.ERROR):
        outcome = db_engine.apply_session_settings(con)
    assert outcome == {"read_only": "failed: RuntimeError", "statement_timeout": "applied"}
    assert "NOT applied" in caplog.text and "Unknown system variable" in caplog.text
    # /healthcheck is public: the error type, never the driver's message
    assert "db-host" not in json.dumps(db_engine.describe())


def test_session_settings_can_be_switched_off_and_bad_values_fall_back(monkeypatch, caplog):
    monkeypatch.setenv("PLANZ_DB_READ_ONLY", "off")
    monkeypatch.setenv("PLANZ_SQL_TIMEOUT_S", "0")
    assert db_engine.session_statements() == []
    with caplog.at_level(logging.ERROR):
        monkeypatch.setenv("PLANZ_DB_READ_ONLY", "maybe")
        monkeypatch.setenv("PLANZ_SQL_TIMEOUT_S", "fast")
        assert [name for name, _ in db_engine.session_statements()] == ["read_only", "statement_timeout"]
    assert "'maybe'" in caplog.text and "'fast'" in caplog.text


def test_the_engine_applies_the_settings_to_a_real_connection(monkeypatch, caplog):
    """SQLite knows neither statement, so this covers the wiring and the fallback: the listener runs on
    connect, both settings are reported as failed, and the connection still answers."""
    from sqlalchemy import create_engine, text
    monkeypatch.delenv("PLANZ_DB_READ_ONLY", raising=False)
    monkeypatch.delenv("PLANZ_SQL_TIMEOUT_S", raising=False)
    engine = db_engine.protect(create_engine("sqlite://"))
    with caplog.at_level(logging.ERROR):
        with engine.connect() as con:
            assert con.execute(text("SELECT 1")).scalar() == 1
    last = db_engine.describe()["last_connection"]
    assert set(last) == {"read_only", "statement_timeout"} and all(v.startswith("failed") for v in last.values())
    engine.dispose()