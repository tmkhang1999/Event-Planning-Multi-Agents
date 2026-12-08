"""Lookup by meaning, next to grounding.py's lookup by shared words.

Shared words miss a task whose words differ from the question's: another language ("speaker" asked, "dien gia"
stored), a synonym, or a fact kept in a description under a title about something else ("what load does B07
need" is in the notes of the booth power task). On the two dev events, word match found the task the reference
answer comes from for 69 of 126 one-item questions; adding the three nearest tasks by meaning made it 92.

MeaningIndex keeps one vector per row of a project (title, plus the description for a task) and embeds the
message once per turn. Rows are embedded again only when their text changes. Every failure is logged and
returns nothing: the chat then works from word match alone, as before.
"""
import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict

import numpy as np

logger = logging.getLogger(__name__)

# Read on the dev sets (text-embedding-3-large): when a message names one item, its best row stands out from
# the rest (z about 3.5); for "list everything unfinished" no row does (about 2.5). Below MIN_Z nothing is
# shown, so list questions mostly get no candidates. A row is kept while it is within MAX_GAP of the best.
MIN_Z = 2.5
MAX_GAP = 0.08
MAX_HITS = 3
MAX_TEXT = 2000        # characters of a row sent to the embedder
MAX_PROJECTS = 16      # projects whose vectors stay in memory
# After a failure the embedder is left alone, a little longer each time in a row: one slow call costs seconds
# of word-only search, a dead key ends at one call per RETRY_AFTER_S. A fixed 300 s after any failure once
# left half the lookups of a run without the search by meaning, after a single timeout.
FIRST_RETRY_S = 10
RETRY_AFTER_S = 300


def enabled() -> bool:
    """PLANZ_CHAT_SEMANTIC=0 turns the lookup off (tests, or a deployment without an embedding model)."""
    return os.getenv("PLANZ_CHAT_SEMANTIC", "1").strip().lower() not in ("0", "false", "off", "no")


def row_text(row) -> str:
    return f"{row.title}. {row.desc}".strip()[:MAX_TEXT] if row.desc else row.title[:MAX_TEXT]


class MeaningIndex:
    """Vectors of a project's rows, cached per project. make_embedder() -> an object with embed_documents and
    embed_query (LangChain's Embeddings); it is called on first use so a missing key breaks nothing at start."""

    def __init__(self, make_embedder):
        self._make = make_embedder
        self._embedder = None
        self._cache = OrderedDict()   # project_id -> {(kind, id): (digest, unit vector)}
        self._lock = threading.Lock()
        self._down_until = 0.0
        self._failures = 0   # in a row; a success resets it

    def _unit(self, vectors) -> np.ndarray:
        v = np.asarray(vectors, dtype="float32")
        return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)

    def _vectors(self, project_id, rows: list) -> np.ndarray:
        """One unit vector per row, embedding only rows that are new or whose text changed."""
        with self._lock:
            known = self._cache.setdefault(project_id, {})
            self._cache.move_to_end(project_id)
            while len(self._cache) > MAX_PROJECTS:
                self._cache.popitem(last=False)
            texts = [row_text(r) for r in rows]
            digests = [hashlib.sha1(t.encode("utf-8")).hexdigest() for t in texts]
            todo = [i for i, r in enumerate(rows) if known.get((r.kind, r.id), ("", None))[0] != digests[i]]
        if todo:
            fresh = self._unit(self._embedder.embed_documents([texts[i] for i in todo]))
            with self._lock:
                for i, vec in zip(todo, fresh):
                    known[(rows[i].kind, rows[i].id)] = (digests[i], vec)
                # rows deleted from the project since the last turn
                alive = {(r.kind, r.id) for r in rows}
                for key in [k for k in known if k not in alive]:
                    del known[key]
            logger.info("Embedded %s of %s rows of project %s", len(todo), len(rows), project_id)
        with self._lock:
            return np.stack([known[(r.kind, r.id)][1] for r in rows])

    def _sims(self, project_id, rows: list, message: str):
        """Similarity of the message to each row, or None when the lookup is off or the embedder fails."""
        if not enabled() or not rows or not (message or "").strip() or time.time() < self._down_until:
            return None
        try:
            if self._embedder is None:
                self._embedder = self._make()
            matrix = self._vectors(project_id, rows)
            query = self._unit(self._embedder.embed_query(message.strip()[:MAX_TEXT]))
        except Exception as e:
            self._failures += 1
            wait = min(RETRY_AFTER_S, FIRST_RETRY_S * 2 ** (self._failures - 1))
            self._down_until = time.time() + wait
            logger.error("Lookup by meaning failed (%s in a row), word match only for the next %ss: %s: %s",
                         self._failures, wait, type(e).__name__, e)
            return None
        self._failures = 0
        return matrix @ query

    def rank(self, project_id, rows: list, message: str, k: int = 10) -> list:
        """[(row, similarity)] of the k rows closest in meaning, best first, with no test that one stands
        out: for the search behind a question about one item, where the answer step reads the candidates."""
        rows = [r for r in rows if r.title]
        sims = self._sims(project_id, rows, message)
        if sims is None:
            return []
        return [(rows[i], round(float(sims[i]), 3)) for i in np.argsort(-sims)[:k]]

    def nearest(self, project_id, rows: list, message: str, skip: set | None = None) -> list:
        """[(row, similarity)] of the rows closest in meaning to the message, best first; [] when no row
        stands out, when the lookup is off, or when the embedder fails. skip: (kind, id) already found."""
        rows = [r for r in rows if r.title]
        if len(rows) < 4:
            return []
        sims = self._sims(project_id, rows, message)
        if sims is None:
            return []
        order = np.argsort(-sims)
        best = float(sims[order[0]])
        z = (best - float(sims.mean())) / (float(sims.std()) + 1e-9)
        if z < MIN_Z:
            return []
        skip = skip or set()
        out = []
        for i in order[:MAX_HITS]:
            if best - float(sims[i]) > MAX_GAP:
                break
            if (rows[i].kind, rows[i].id) not in skip:
                out.append((rows[i], round(float(sims[i]), 3)))
        return out
