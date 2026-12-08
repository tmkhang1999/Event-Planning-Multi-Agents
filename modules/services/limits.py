"""How much one request, and one caller, may ask of the server.

  PLANZ_MAX_MESSAGE_CHARS       4000   a chat message, a planner brief, a command or a question
  PLANZ_MAX_PAYLOAD_CHARS      20000   a JSON document sent as text (/schedule, /description, /dependency,
                                       /budget_category)
  PLANZ_MAX_DESCRIPTION_TASKS     60   tasks one /description request may ask steps for (one model call each)
  PLANZ_REQUEST_TIMEOUT_S        300   seconds before a request is answered 504; 0 = no deadline
  PLANZ_RATE_LIMIT_PER_MIN        60   requests per caller per minute on the endpoints that call a model;
                                       0 = no limit
  PLANZ_SERVICE_RATE_LIMIT_PER_MIN 600 the same for a server caller (X-API-Key) on a request that names no end
                                       user: one server speaks for many people; 0 = no limit

The two size limits are read once at start-up (they are part of the request models); the others on each
request. A value that is not a whole number is ignored with a logged reason and the default is used.

The rate limit lives in this process's memory, which is enough for one worker; several workers or instances
would each count on their own.
"""
import asyncio
import logging
import math
import os
import threading
import time
from collections import deque

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from modules.services import auth

logger = logging.getLogger(__name__)

DEFAULTS = {
    "PLANZ_MAX_MESSAGE_CHARS": 4000,
    "PLANZ_MAX_PAYLOAD_CHARS": 20000,
    "PLANZ_MAX_DESCRIPTION_TASKS": 60,
    "PLANZ_REQUEST_TIMEOUT_S": 300,
    "PLANZ_RATE_LIMIT_PER_MIN": 60,
    "PLANZ_SERVICE_RATE_LIMIT_PER_MIN": 600,
}
MAX_ID_CHARS = 100       # conversation ids, project ids, actor names
MAX_TITLE_CHARS = 300    # a task or event title, a budget as the user typed it
MAX_URL_CHARS = 500
MAX_OPS = 200            # typed edits in one /ops request
DESCRIPTION_WORKERS = 8  # model calls /description runs at the same time
RATE_WINDOW_S = 60.0
MAX_TRACKED_CALLERS = 10000


def env_int(name: str, minimum: int = 0) -> int:
    default = DEFAULTS[name]
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.error("%s=%r is not a whole number; using the default %s", name, raw, default)
        return default
    if value < minimum:
        logger.error("%s=%s is below %s; using the default %s", name, value, minimum, default)
        return default
    return value


MAX_MESSAGE_CHARS = env_int("PLANZ_MAX_MESSAGE_CHARS", minimum=1)
MAX_PAYLOAD_CHARS = env_int("PLANZ_MAX_PAYLOAD_CHARS", minimum=1)


def check_length(text: str | None, field: str, limit: int | None = None) -> None:
    """For a field whose model allows a whole JSON document but whose endpoint takes a short message."""
    limit = MAX_MESSAGE_CHARS if limit is None else limit
    if text is not None and len(text) > limit:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"{field} is {len(text)} characters; at most {limit} are accepted.")


def max_description_tasks() -> int:
    return env_int("PLANZ_MAX_DESCRIPTION_TASKS", minimum=1)


# ---------- rate limit ----------

class RateLimiter:
    """Sliding window: at most `limit` requests per caller in the last RATE_WINDOW_S seconds."""

    def __init__(self, now=time.monotonic):
        self._now = now
        self._lock = threading.Lock()
        self._calls: dict = {}

    def retry_after(self, key: str, limit: int) -> float:
        """0 when the request may go ahead (and is counted); otherwise the seconds until a slot frees up."""
        if limit <= 0:
            return 0.0
        now = self._now()
        with self._lock:
            calls = self._calls.setdefault(key, deque())
            while calls and now - calls[0] >= RATE_WINDOW_S:
                calls.popleft()
            if len(calls) >= limit:
                return max(RATE_WINDOW_S - (now - calls[0]), 0.001)
            calls.append(now)
            if len(self._calls) > MAX_TRACKED_CALLERS:
                self._forget_idle(now)
            return 0.0

    def _forget_idle(self, now: float) -> None:
        for key in [k for k, calls in self._calls.items() if not calls or now - calls[-1] >= RATE_WINDOW_S]:
            del self._calls[key]

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()


limiter = RateLimiter()


def caller_key(request: Request, claims=None, user_id=None) -> str:
    """Who is counted: the user of a verified token, else the user id in the body (the caller is then
    trusted to say who it is, as it is for everything else while auth is off), else the client address.
    A server caller (X-API-Key) is counted per end user when the request names one, in the body or in the
    X-PlanZ-User header; otherwise as the server itself, with its own larger budget: all its users come from
    one address, so counting the address would let one user use up everyone's minute."""
    if claims is not None and claims.user_id is not None:
        return f"user:{claims.user_id}"
    if user_id is not None:
        return f"user:{user_id}"
    if claims is not None and getattr(claims, "service", None):
        return f"user:{claims.end_user}" if claims.end_user else f"service:{claims.service}"
    return f"ip:{request.client.host if request.client else 'unknown'}"


def check_rate(key: str) -> None:
    limit = env_int("PLANZ_SERVICE_RATE_LIMIT_PER_MIN" if key.startswith("service:") else "PLANZ_RATE_LIMIT_PER_MIN")
    wait = limiter.retry_after(key, limit)
    if wait:
        seconds = math.ceil(wait)
        logger.warning("Rate limit: %s is over %s requests a minute", key, limit)
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=f"Too many requests: at most {limit} a minute. Try again in {seconds} seconds.",
                            headers={"Retry-After": str(seconds)})


async def rate_limited(request: Request, claims=Depends(auth.token_claims)) -> None:
    """FastAPI dependency for endpoints whose body names no user."""
    check_rate(caller_key(request, claims))


# ---------- deadline ----------

def _log_late(task) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error("A request that had already been answered 504 then failed: %s: %s", type(error).__name__, error)


class DeadlineMiddleware:
    """Answers 504 when a request is not done after PLANZ_REQUEST_TIMEOUT_S seconds.

    The handlers are plain functions on worker threads, and a thread cannot be stopped from outside: the
    work goes on until its own model and database timeouts end it, and its answer is then dropped. So this
    bounds how long a caller waits, not how long the server works; PLANZ_LLM_TIMEOUT bounds each model call.
    """

    def __init__(self, app, seconds: float | None = None):
        self.app = app
        self._seconds = seconds  # None: read the environment on each request

    async def __call__(self, scope, receive, send):
        seconds = self._seconds if self._seconds is not None else env_int("PLANZ_REQUEST_TIMEOUT_S")
        if scope["type"] != "http" or not seconds:
            return await self.app(scope, receive, send)
        state = {"started": False, "timed_out": False}

        async def guarded_send(message):
            if state["timed_out"]:
                return  # the caller already has the 504
            if message["type"] == "http.response.start":
                state["started"] = True
            await send(message)

        task = asyncio.ensure_future(self.app(scope, receive, guarded_send))
        try:
            done, _ = await asyncio.wait({task}, timeout=seconds)
        except asyncio.CancelledError:  # the caller went away
            task.cancel()
            raise
        if done:
            return task.result()
        if state["started"]:
            return await task  # the answer is already on its way; a second one cannot be sent
        state["timed_out"] = True
        task.add_done_callback(_log_late)
        logger.error("%s %s not done after %s s; answered 504, the work continues in the background",
                     scope.get("method"), scope.get("path"), seconds)
        answer = JSONResponse(status_code=status.HTTP_504_GATEWAY_TIMEOUT, content={
            "error": "request_timeout",
            "message": f"The request took longer than {seconds:g} seconds. Please try again."})
        await answer(scope, receive, send)
