import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILURE_SET = json.loads((Path(__file__).parent / "failure_set.json").read_text(encoding="utf-8"))["cases"]


def cases(kind):
    return [pytest.param(c, id=c["id"]) for c in FAILURE_SET if c["kind"] == kind]


def import_graph_module(dotted: str):
    """Import an agent module without running modules/services/graphs/__init__.py.

    That __init__ also imports the SQL agent, which connects to MySQL at import time; the planner and
    suggester do not need a database, so the eval should not either.
    """
    import importlib
    import types
    pkg = "modules.services.graphs"
    if pkg not in sys.modules:
        stub = types.ModuleType(pkg)
        stub.__path__ = [str(ROOT / "modules" / "services" / "graphs")]
        sys.modules[pkg] = stub
    return importlib.import_module(dotted)


def pytest_configure(config):
    config.addinivalue_line("markers", "live: calls the OpenAI API; run with PLANZ_LIVE_EVAL=1")
