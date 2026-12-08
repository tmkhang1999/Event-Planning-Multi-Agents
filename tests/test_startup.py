"""The app starts without the embedding model: example indexes are built on first use, with a timeout."""
import importlib
import logging
import sys
import threading

import pytest
from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import DeterministicFakeEmbedding

from conftest import import_graph_module
from modules.services import common, llm

EXAMPLES = [{"input": "dam cuoi 300 khach", "answer": "A"}, {"input": "tat nien cong ty", "answer": "B"},
            {"input": "sinh nhat be 1 tuoi", "answer": "C"}]


class CountingEmbedder:
    """An embeddings factory that counts how often it is asked for, and can be made to fail."""

    def __init__(self, error=None):
        self.made, self.error = 0, error

    def __call__(self):
        self.made += 1
        if self.error is not None:
            raise self.error
        return DeterministicFakeEmbedding(size=16)


def test_nothing_is_embedded_until_the_first_selection():
    embedder = CountingEmbedder()
    selector = common.create_example_selector(EXAMPLES, embedder, FAISS, 2, ["input"])
    assert embedder.made == 0 and selector.state == "not_built_yet"
    picked = selector.select_examples({"input": "dam cuoi"})
    assert len(picked) == 2 and {"input", "answer"} <= set(picked[0])
    selector.select_examples({"input": "tat nien"})
    assert embedder.made == 1 and selector.state == "ready"  # built once, reused


def test_two_first_requests_build_one_index():
    embedder = CountingEmbedder()
    selector = common.create_example_selector(EXAMPLES, embedder, FAISS, 1, ["input"])
    results = []
    threads = [threading.Thread(target=lambda: results.append(selector.select_examples({"input": "dam cuoi"})))
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert embedder.made == 1 and all(len(r) == 1 for r in results)


def test_a_failed_build_means_no_examples_a_logged_reason_and_a_later_retry(monkeypatch, caplog):
    embedder = CountingEmbedder(error=RuntimeError("Incorrect API key provided: sk-abc123secret\nmore"))
    selector = common.create_example_selector(EXAMPLES, embedder, FAISS, 2, ["input"])
    with caplog.at_level(logging.ERROR, logger="modules.services.common"):
        assert selector.select_examples({"input": "dam cuoi"}) == []
    assert selector.state == "failed" and selector.error == "RuntimeError"  # the health check shows the class only
    assert "sk-abc123secret" not in caplog.text and "Incorrect API key provided: sk-***" in caplog.text
    assert "without examples" in caplog.text

    assert selector.select_examples({"input": "dam cuoi"}) == []
    assert embedder.made == 1  # not asked again inside the retry window: a dead key costs one call

    embedder.error = None
    monkeypatch.setattr(common, "RETRY_AFTER_S", 0)
    selector._retry_at = 0.0
    assert len(selector.select_examples({"input": "dam cuoi"})) == 2
    assert selector.state == "ready" and selector.error is None


def test_a_question_that_cannot_be_embedded_gets_no_examples(caplog):
    class BreaksOnQuery(DeterministicFakeEmbedding):
        def embed_query(self, text):
            raise TimeoutError("embedding timed out")

    selector = common.create_example_selector(EXAMPLES, lambda: BreaksOnQuery(size=16), FAISS, 2, ["input"])
    with caplog.at_level(logging.ERROR, logger="modules.services.common"):
        assert selector.select_examples({"input": "dam cuoi"}) == []
    assert selector.state == "ready" and "TimeoutError" in caplog.text


def test_status_lists_each_selector_by_the_module_that_made_it():
    selector = common.create_example_selector(EXAMPLES, CountingEmbedder(), FAISS, 1, ["input"])
    row = next(r for r in common.selector_status() if r["name"] == "test_startup")
    assert row == {"name": "test_startup", "state": "not_built_yet"}
    selector.select_examples({"input": "x"})
    assert any(r == {"name": "test_startup", "state": "ready"} for r in common.selector_status())


@pytest.fixture
def no_embedding_calls(monkeypatch, tmp_path):
    """The real create_example_selector, with an embeddings factory that fails the test if it is called."""
    calls = []

    def embeddings():
        calls.append(1)
        raise AssertionError("the embedding model was called at import or construction time")

    monkeypatch.setattr(llm, "embeddings", embeddings)
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    return calls


PLANNER_MODULES = ("modules.services.graphs.event_schedule.event_planner",
                   "modules.services.graphs.event_suggestion.event_suggester")
TOOL_MODULES = ("modules.services.tools.budget_category.budget_categorizer",
                "modules.services.tools.dependency.dependency_detector",
                "modules.services.tools.task_description.description_generator")


def test_importing_and_building_the_planner_agents_embeds_nothing(no_embedding_calls, monkeypatch):
    for name in PLANNER_MODULES + TOOL_MODULES + ("modules.services.tools",):
        monkeypatch.delitem(sys.modules, name, raising=False)  # import them again, with the failing embedder
    planner = import_graph_module(PLANNER_MODULES[0])
    suggester = import_graph_module(PLANNER_MODULES[1])
    tools = importlib.import_module("modules.services.tools")
    agents = [planner.EventPlanner("gpt-4o-mini", 0), suggester.EventSuggester("gpt-4o-mini", 0),
              tools.BudgetCategorizer("gpt-4o-mini", 0), tools.DependencyDetector("gpt-4o-mini", 0),
              tools.DescriptionGenerator("gpt-4o-mini", 0)]
    assert len(agents) == 5 and no_embedding_calls == []
    names = {r["name"] for r in common.selector_status() if r["state"] == "not_built_yet"}
    assert {"event_planner", "event_suggester", "budget_categorizer", "dependency_detector",
            "description_generator"} <= names
    for name in PLANNER_MODULES + TOOL_MODULES + ("modules.services.tools",):
        sys.modules.pop(name, None)  # they hold the failing embedder


def test_the_schedule_prompt_still_formats_when_the_examples_cannot_be_built(monkeypatch, tmp_path, caplog):
    def embeddings():
        raise ConnectionError("no network")

    monkeypatch.setattr(llm, "embeddings", embeddings)
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    monkeypatch.delitem(sys.modules, PLANNER_MODULES[0], raising=False)
    planner = import_graph_module(PLANNER_MODULES[0])
    try:
        with caplog.at_level(logging.ERROR, logger="modules.services.common"):
            text = planner.EVENT_SCHEDULE_PROMPT_TEMPLATE.format(input="dam cuoi 300 khach", current_date="2026-12-07")
        assert "Extracted event details: dam cuoi 300 khach" in text
        assert "ConnectionError" in caplog.text and "event_planner" in caplog.text
    finally:
        sys.modules.pop(PLANNER_MODULES[0], None)


def test_the_index_is_built_from_the_configured_embedding_server_on_first_use(monkeypatch):
    from fake_openai_server import FakeOpenAIServer
    server = FakeOpenAIServer(lambda body: {"content": "unused"})
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", server.url)
    monkeypatch.delenv("PLANZ_EMBED_BASE_URL", raising=False)
    monkeypatch.delenv("PLANZ_LLM_FALLBACK_BASE_URL", raising=False)
    try:
        selector = common.create_example_selector(EXAMPLES, llm.embeddings, FAISS, 2, ["input"])
        assert server.requests == []
        assert len(selector.select_examples({"input": "dam cuoi"})) == 2
        # The examples first (one batch with langchain-openai 1.x, one request each before), then the question.
        paths = [path for path, _ in server.requests]
        assert set(paths) == {"/v1/embeddings"} and 2 <= len(paths) <= len(EXAMPLES) + 1
        selector.select_examples({"input": "tat nien"})
        assert len(server.requests) == len(paths) + 1  # the examples are not embedded again
    finally:
        server.close()


# ---------- embedding client limits ----------

def test_embedding_calls_have_a_timeout_and_one_retry(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    for name in ("PLANZ_LLM_BASE_URL", "PLANZ_EMBED_BASE_URL", "PLANZ_LLM_FALLBACK_BASE_URL", "PLANZ_EMBED_TIMEOUT",
                 "PLANZ_LLM_MAX_RETRIES"):
        monkeypatch.delenv(name, raising=False)
    e = llm.embeddings()
    assert e.request_timeout == llm.DEFAULT_EMBED_TIMEOUT == 30.0 and e.max_retries == 1
    monkeypatch.setenv("PLANZ_EMBED_TIMEOUT", "5")
    monkeypatch.setenv("PLANZ_LLM_MAX_RETRIES", "0")
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    local = llm.embeddings()
    assert local.request_timeout == 5.0 and local.max_retries == 0
    monkeypatch.setenv("PLANZ_LLM_FALLBACK_BASE_URL", "http://localhost:11435/v1")
    assert llm._fallback_embeddings().request_timeout == 5.0


def test_a_bad_embedding_timeout_says_why(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    monkeypatch.setenv("PLANZ_EMBED_TIMEOUT", "soon")
    with pytest.raises(ValueError, match="PLANZ_EMBED_TIMEOUT"):
        llm.embeddings()


def test_a_dead_embedding_server_gives_up_inside_the_timeout(monkeypatch):
    """A server that accepts the connection and never answers: the call must end, not hang."""
    import socket
    import time
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", f"http://127.0.0.1:{listener.getsockname()[1]}/v1")
    monkeypatch.setenv("PLANZ_EMBED_TIMEOUT", "0.3")
    monkeypatch.setenv("PLANZ_LLM_MAX_RETRIES", "0")
    monkeypatch.delenv("PLANZ_EMBED_BASE_URL", raising=False)
    monkeypatch.delenv("PLANZ_LLM_FALLBACK_BASE_URL", raising=False)
    try:
        selector = common.create_example_selector(EXAMPLES, llm.embeddings, FAISS, 2, ["input"])
        start = time.perf_counter()
        assert selector.select_examples({"input": "dam cuoi"}) == []
        assert time.perf_counter() - start < 5
        assert selector.state == "failed" and "Timeout" in selector.error
    finally:
        listener.close()
