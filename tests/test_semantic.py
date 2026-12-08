"""The search by meaning must survive a failing embedder: word-only for a short while, then it tries again."""
from types import SimpleNamespace

from conftest import import_graph_module

semantic = import_graph_module("modules.services.graphs.event_database.semantic")


class Embedder:
    def __init__(self):
        self.fail, self.calls = False, 0

    def _vec(self, text):
        return [1.0, 0.0] if "venue" in text.lower() else [0.0, 1.0]

    def embed_documents(self, texts):
        self.calls += 1
        if self.fail:
            raise TimeoutError("embedding timed out")
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        self.calls += 1
        if self.fail:
            raise TimeoutError("embedding timed out")
        return self._vec(text)


def _rows():
    return [SimpleNamespace(kind="task", id=1, title="Book venue", text="Book venue"),
            SimpleNamespace(kind="task", id=2, title="Print cards", text="Print cards")]


def test_one_failure_costs_seconds_and_repeated_failures_back_off(monkeypatch):
    monkeypatch.setenv("PLANZ_CHAT_SEMANTIC", "1")   # the test suite turns the search off by default
    now = [1000.0]
    monkeypatch.setattr(semantic.time, "time", lambda: now[0])
    monkeypatch.setattr(semantic, "row_text", lambda r: r.text)
    embedder = Embedder()
    index = semantic.MeaningIndex(lambda: embedder)
    rows = _rows()
    assert index._sims(7, rows, "the venue") is not None

    embedder.fail = True
    assert index._sims(7, rows, "the venue") is None
    assert index._down_until - now[0] == semantic.FIRST_RETRY_S      # not the long wait after one failure
    calls = embedder.calls
    assert index._sims(7, rows, "the venue") is None and embedder.calls == calls   # left alone meanwhile

    waits = []
    for _ in range(8):                                               # a dead key: the wait grows, then is capped
        now[0] = index._down_until + 1
        assert index._sims(7, rows, "the venue") is None
        waits.append(index._down_until - now[0])
    assert waits == sorted(waits) and waits[-1] == semantic.RETRY_AFTER_S

    embedder.fail = False
    now[0] = index._down_until + 1
    assert index._sims(7, rows, "the venue") is not None and index._failures == 0
    embedder.fail = True
    assert index._sims(7, rows, "the venue") is None
    assert index._down_until - now[0] == semantic.FIRST_RETRY_S      # a success reset the count
