"""Deploy settings that are easy to break without noticing: the image build, the health check, where the
SQL agent's log goes and how the MySQL pool is set up."""
import ast
import logging
import os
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
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == "from_uri"]
    assert len(calls) == 1
    engine_args = next(k.value for k in calls[0].keywords if k.arg == "engine_args")
    assert isinstance(engine_args, ast.Call) and engine_args.func.id == "mysql_engine_args"
