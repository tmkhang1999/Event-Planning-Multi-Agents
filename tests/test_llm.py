"""One place builds every chat model and embedding, so the app can run on OpenAI or on any
OpenAI-compatible server (Ollama, LM Studio, vLLM) by setting environment variables.

Written before the code (test-first).
"""
from pathlib import Path

import pytest

from modules.services import llm

ROOT = Path(__file__).resolve().parents[1]
ENV = ("PLANZ_LLM_BASE_URL", "PLANZ_LLM_API_KEY", "PLANZ_LLM_MODEL", "PLANZ_EMBED_MODEL", "PLANZ_EMBED_BASE_URL",
       "OPENAI_API_KEY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def test_default_is_openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    m = llm.chat_model("gpt-4o-mini", temperature=0.3)
    assert m.model_name == "gpt-4o-mini" and m.temperature == 0.3 and not m.openai_api_base
    e = llm.embeddings()
    assert not e.openai_api_base and e.check_embedding_ctx_length is True
    assert llm.describe()["provider"] == "openai"


def test_local_server(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1/")
    monkeypatch.setenv("PLANZ_LLM_MODEL", "qwen2.5-coder:7b")
    m = llm.chat_model("gpt-4o-mini", temperature=0.5)
    assert m.model_name == "qwen2.5-coder:7b" and m.openai_api_base == "http://localhost:11434/v1"
    assert m.openai_api_key.get_secret_value()  # local servers ignore it, the client still needs one
    e = llm.embeddings()
    assert e.model == llm.DEFAULT_LOCAL_EMBED_MODEL and e.openai_api_base == "http://localhost:11434/v1"
    assert e.check_embedding_ctx_length is False  # OpenAI's tokenizer means nothing to a local model
    d = llm.describe()
    assert d == {"provider": "http://localhost:11434/v1", "chat_model": "qwen2.5-coder:7b",
                 "embed_model": llm.DEFAULT_LOCAL_EMBED_MODEL, "embed_base_url": "http://localhost:11434/v1"}


def test_local_chat_with_openai_embeddings(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_EMBED_BASE_URL", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    e = llm.embeddings()
    assert not e.openai_api_base and e.check_embedding_ctx_length is True


def test_model_name_kept_when_no_override(monkeypatch):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    assert llm.chat_model("llama3.1:8b").model_name == "llama3.1:8b"


@pytest.mark.parametrize("url", ["localhost:11434", "ftp://x/v1", "http://"])
def test_bad_base_url_says_why(monkeypatch, url):
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", url)
    with pytest.raises(ValueError, match="PLANZ_LLM_BASE_URL"):
        llm.chat_model("x")


def test_configured():
    assert llm.configured() is False


@pytest.mark.parametrize("name,value", [("OPENAI_API_KEY", "sk-x"), ("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")])
def test_configured_by_key_or_server(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert llm.configured() is True


def test_command_bar_uses_a_local_server_without_an_openai_key(monkeypatch):
    from modules.services.command_bar import default_llm
    assert default_llm() is None
    monkeypatch.setenv("PLANZ_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PLANZ_LLM_MODEL", "qwen3:8b")
    assert default_llm().model_name == "qwen3:8b"


def test_no_module_builds_openai_clients_directly():
    """Otherwise a local run silently calls OpenAI for that one agent."""
    offenders = []
    for path in (ROOT / "modules").rglob("*.py"):
        if path.name == "llm.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "ChatOpenAI(" in text or "OpenAIEmbeddings" in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []
