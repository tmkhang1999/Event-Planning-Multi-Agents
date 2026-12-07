import os
import glob
import importlib.util
import logging
import re
import sys
import threading
import time
import weakref

from langchain_core.example_selectors import BaseExampleSelector, SemanticSimilarityExampleSelector
from langchain_core.prompts import FewShotPromptTemplate, PromptTemplate

logger = logging.getLogger(__name__)

RETRY_AFTER_S = 300  # after a failed build the embedding model is left alone this long
_SECRET = re.compile(r"sk-[A-Za-z0-9_*\-]+")
_selectors = weakref.WeakSet()


def load_and_merge_examples(directory_path):
    merged_examples = []

    # Construct the pattern to match all Python files in the directory
    pattern = os.path.join(directory_path, "*.py")

    # Use glob to find all files matching the pattern
    for file_path in glob.glob(pattern):
        # Skip __init__.py.py files
        if "__init__.py" in file_path:
            continue

        # Dynamically import the module based on the file path
        module_name = os.path.basename(file_path)[:-3]  # Remove '.py' from the end
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        # Inspect all attributes of the module and merge if they are lists
        for attr_name in dir(module):
            attr_value = getattr(module, attr_name)
            if isinstance(attr_value, list):  # Check if the attribute is a list
                merged_examples.extend(attr_value)

    return merged_examples


def create_few_shot_prompt_template(example_selector, example_prompt, prefix, suffix, input_variables,
                                    example_separator="\n\n"):
    """Utility method to create a FewShotPromptTemplate."""
    return FewShotPromptTemplate(
        example_selector=example_selector,
        example_prompt=PromptTemplate.from_template(example_prompt),
        prefix=prefix,
        suffix=suffix,
        input_variables=input_variables,
        example_separator=example_separator
    )


def _reason(error: Exception) -> str:
    """One line for the log; a provider's message can quote part of the key."""
    first_line = str(error).splitlines()[0][:200] if str(error) else ""
    return f"{type(error).__name__}: {_SECRET.sub('sk-***', first_line)}".rstrip(": ")


class LazyExampleSelector(BaseExampleSelector):
    """Few-shot examples picked by meaning; the index is built on first use, not when the module is imported.

    Building it embeds every example, which is a network call: at import time that meant about seven calls
    before the app could answer its health check, and a missing key or a dead network took a whole router
    down. Now the app starts without the embedding model. If the index cannot be built, or the question
    cannot be embedded, the prompt goes out with no examples, the reason is logged, and the build is tried
    again after RETRY_AFTER_S.
    """

    def __init__(self, build, name: str = "examples"):
        self._build = build
        self.name = name
        self._built = None
        self._lock = threading.Lock()
        self._retry_at = 0.0
        self.error = None
        _selectors.add(self)

    def _selector(self):
        if self._built is not None:
            return self._built
        with self._lock:  # two first requests at once build one index, not two
            if self._built is not None:
                return self._built
            if time.monotonic() < self._retry_at:
                return None
            try:
                started = time.perf_counter()
                self._built = self._build()
                self.error = None
                logger.info("Example index for %s built in %.1f s", self.name, time.perf_counter() - started)
            except Exception as e:  # no key, no network, embedding model missing on a local server
                # /healthcheck is public and shows this: the error class only, the message stays in the log.
                self.error = type(e).__name__
                self._retry_at = time.monotonic() + RETRY_AFTER_S
                logger.error("Example index for %s not built (%s); prompts go out without examples, next try "
                             "in %s s", self.name, _reason(e), RETRY_AFTER_S)
            return self._built

    def select_examples(self, input_variables):
        selector = self._selector()
        if selector is None:
            return []
        try:
            return selector.select_examples(input_variables)
        except Exception as e:  # the question could not be embedded
            logger.error("Examples for %s not selected (%s); this prompt goes out without examples",
                         self.name, _reason(e))
            return []

    def add_example(self, example):
        selector = self._selector()
        return selector.add_example(example) if selector is not None else None

    @property
    def state(self) -> str:
        return "ready" if self._built is not None else ("failed" if self.error else "not_built_yet")


def selector_status() -> list:
    """For /healthcheck: which example indexes are built, waiting for their first request, or failed."""
    return sorted(({"name": s.name, "state": s.state, **({"reason": s.error} if s.error else {})}
                   for s in list(_selectors)), key=lambda row: row["name"])


def _caller_module() -> str:
    """The module that asked for a selector, as its name in logs; the call sites pass no name."""
    try:
        return sys._getframe(2).f_globals.get("__name__", "examples").rsplit(".", 1)[-1]
    except (AttributeError, ValueError):  # an interpreter without frame access
        return "examples"


def create_example_selector(examples, embeddings, vector_store, k, input_keys):
    """A SemanticSimilarityExampleSelector over the examples, built on first use (see LazyExampleSelector).
    embeddings is called with no arguments when the index is built."""
    def build():
        return SemanticSimilarityExampleSelector.from_examples(
            examples,
            embeddings(),
            vector_store,
            k=k,
            input_keys=input_keys
        )
    return LazyExampleSelector(build, _caller_module())
