import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILURE_SET = json.loads((Path(__file__).parent / "failure_set.json").read_text(encoding="utf-8"))["cases"]


def cases(kind):
    return [pytest.param(c, id=c["id"]) for c in FAILURE_SET if c["kind"] == kind]


def import_skipping_init(dotted: str, package: str):
    """Import a module without running its package __init__.py.

    modules/services/graphs/__init__.py and modules/routers/__init__.py import the SQL agent, which
    connects to MySQL at import time; the planner, suggester and plan router do not need a database.
    """
    import importlib
    import types
    if package not in sys.modules:
        stub = types.ModuleType(package)
        stub.__path__ = [str(ROOT.joinpath(*package.split(".")))]
        sys.modules[package] = stub
    return importlib.import_module(dotted)


def import_graph_module(dotted: str):
    return import_skipping_init(dotted, "modules.services.graphs")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: calls the OpenAI API; run with PLANZ_LIVE_EVAL=1")


@pytest.fixture(autouse=True)
def _private_trace_db(tmp_path, monkeypatch):
    """Traces from tests go to a temporary file, never to the real app-data DB."""
    monkeypatch.setenv("PLANZ_TRACE_DB", str(tmp_path / "traces.sqlite"))
    # Lookup by meaning calls an embedding model: off in tests, which give it a fake embedder when they need it.
    monkeypatch.setenv("PLANZ_CHAT_SEMANTIC", "0")
    # The rate limit counts per process, so one test's requests would count against the next test's.
    monkeypatch.setenv("PLANZ_RATE_LIMIT_PER_MIN", "0")
