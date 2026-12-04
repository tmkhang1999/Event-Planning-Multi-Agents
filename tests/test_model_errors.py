"""What the user sees when a model call fails, and that one slow call cannot freeze the server.

Written before the code (test-first).
"""
import ast
import asyncio
import json
from pathlib import Path

import httpx
import openai
import pytest

from modules.services import llm

ROOT = Path(__file__).resolve().parents[1]
REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _status(code, body=None):
    return httpx.Response(code, request=REQUEST, json=body or {})


QUOTA_BODY = {"code": "insufficient_quota", "message": "You have no credits remaining."}
CASES = [
    (openai.APITimeoutError(request=REQUEST), 504, "model_timeout"),
    (openai.APIConnectionError(request=REQUEST), 503, "model_unreachable"),
    (openai.AuthenticationError("Incorrect API key provided: sk-abc***xyz", response=_status(401), body=None),
     503, "model_unavailable"),
    (openai.RateLimitError("quota", response=_status(429), body=QUOTA_BODY), 503, "model_unavailable"),
    (openai.RateLimitError("slow down", response=_status(429), body={"code": "rate_limit_exceeded"}), 429, "model_busy"),
    (openai.InternalServerError("overloaded", response=_status(503), body=None), 503, "model_unavailable"),
    (llm.FallbackFailed("gpt-4o-mini failed and the fallback model failed too"), 503, "model_unavailable"),
]


@pytest.mark.parametrize("exc,status,code", CASES, ids=[c[2] + "-" + type(c[0]).__name__ for c in CASES])
def test_model_errors_become_plain_answers(exc, status, code):
    got = llm.model_error(exc)
    assert got is not None and got[0] == status and got[1] == code
    assert "sk-" not in got[2] and got[2].isascii()


def test_a_bad_request_is_not_a_model_outage():
    """A 400 is our bug: it stays a 500 so it gets noticed."""
    exc = openai.BadRequestError("Unsupported value", response=_status(400), body=None)
    assert llm.model_error(exc) is None
    assert llm.model_error(ValueError("x")) is None


def test_the_app_answers_model_errors_with_their_status():
    import app as app_module
    handler = app_module.app.exception_handlers[openai.APIError]
    response = asyncio.run(handler(None, openai.APITimeoutError(request=REQUEST)))
    body = json.loads(response.body)
    assert response.status_code == 504 and body["error"] == "model_timeout" and body["message"]
    assert app_module.app.exception_handlers[llm.FallbackFailed]


@pytest.mark.parametrize("path", ["modules/routers/chat_router.py", "modules/routers/trial_router.py"])
def test_model_routes_do_not_block_the_event_loop(path):
    """An 'async def' route that calls a model synchronously stops every other request (and /healthcheck)
    until the model answers; a plain 'def' route runs in FastAPI's thread pool instead."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    routes = [f.name for f in ast.walk(tree) if isinstance(f, ast.AsyncFunctionDef)
              and any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") in ("post", "get") for d in f.decorator_list)]
    assert routes == []


def test_openai_retries_once_by_default(monkeypatch):
    """The client's default is 2 retries, so one call could take 3 x the timeout."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    for name in ("PLANZ_LLM_MAX_RETRIES", "PLANZ_LLM_BASE_URL", "PLANZ_LLM_FALLBACK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    assert llm.chat_model("gpt-4o-mini").max_retries == 1
    monkeypatch.setenv("PLANZ_LLM_MAX_RETRIES", "0")
    assert llm.chat_model("gpt-4o-mini").max_retries == 0
