import importlib
import logging
import os
import re

import uvicorn
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPBearer

from modules.services import auth, common, errors, limits, llm
from utils import db_engine
from utils.config import ConfigManager

logger = logging.getLogger(__name__)
# Read config without utils.settings, which connects to MySQL on import.
config_manager = ConfigManager(os.path.join(os.path.dirname(__file__), "utils", "config.yml"))

# The two ways to sign in, named here only so /docs shows an "Authorize" button for each; the check itself is
# modules/services/auth.py (auto_error=False: these never refuse a request).
app = FastAPI(title="PlanZ AI", dependencies=[
    Depends(APIKeyHeader(name="X-API-Key", auto_error=False, description="A server's key (PLANZ_API_KEYS).")),
    Depends(HTTPBearer(auto_error=False, description="A user's token from POST /auth/token.")),
])
if auth.mode() != "enforce":
    logger.warning("PLANZ_AUTH_MODE=%s: no caller is refused, so anyone who can reach this API can name any "
                   "project and read it. On a server set PLANZ_API_KEYS and PLANZ_AUTH_MODE=enforce.", auth.mode())

# Added first so it sits inside CORS: its 504 then carries the CORS headers too.
app.add_middleware(limits.DeadlineMiddleware)

# PLANZ_CORS_ORIGINS lists the origins a browser may call from; unset allows any origin, as before.
app.add_middleware(
    CORSMiddleware,
    allow_origins=auth.cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],  # Allows all methods
    allow_headers=["*"],  # Allows all headers
    # A page on another origin can only read the headers named here; it needs this one to wait out a 429.
    expose_headers=["Retry-After"],
)



async def model_error_handler(request, exc):
    """A model that times out, is down or has a dead key: a clear status and message, not a bare 500."""
    found = llm.model_error(exc)
    if found is None:
        logger.exception("Model call failed with an error that is not an outage", exc_info=exc)
        return JSONResponse(status_code=500, content=errors.body(500, "Something went wrong."))
    status_code, code, message = found
    logger.error("Model call failed: %s -> %s", type(exc).__name__, code)
    return JSONResponse(status_code=status_code, content=errors.body(status_code, message, code=code))


# Every other error gets the same body shape: {"error", "message", "detail"} (modules/services/errors.py).
errors.install(app)


try:
    import openai
    app.add_exception_handler(openai.APIError, model_error_handler)
except ImportError:  # the openai package comes with langchain-openai; without it no model can be called anyway
    pass
app.add_exception_handler(llm.FallbackFailed, model_error_handler)

# Settings whose value must not be read from a public page, whatever error text carries it.
_PRIVATE_SETTINGS = ("PLANZ_HOST", "PLANZ_USER", "PLANZ_DATABASE", "PLANZ_PASSWORD", "OPENAI_API_KEY",
                     "PLANZ_LLM_API_KEY", "PLANZ_AUTH_SECRET", "PLANZ_AUTH_SECRET_PREVIOUS")


def public_reason(error: Exception) -> str:
    """Why a router did not load, for /healthcheck, which anyone can read: the kind of error and its first
    line, with keys and the database's address, user and name taken out. The log has the full text."""
    message = str(error).splitlines()[0][:300] if str(error) else ""
    message = re.sub(r"sk-[A-Za-z0-9_*\-]+", "sk-***", message)
    values = [os.getenv(name) or "" for name in _PRIVATE_SETTINGS]
    values += [entry.partition(":")[2] for entry in (os.getenv("PLANZ_API_KEYS") or "").split(",")]
    for value in sorted((v.strip() for v in values), key=len, reverse=True):
        if len(value) >= 3:  # shorter values (a port, "db") would blank ordinary words
            message = message.replace(value, "***")
    return f"{type(error).__name__}: {message}"


# Each router is loaded on its own: chat needs MySQL and OpenAI, trial needs both too, plan needs neither.
# Feedback is its own router so a rating can still be saved while the chat router is down.
# A router that fails to load is skipped and its reason is shown by /healthcheck.
ROUTERS = [
    ("modules.routers.trial_router", "trial_router", "trial"),
    ("modules.routers.chat_router", "chat_router", "chat"),
    ("modules.routers.plan_router", "plan_router", "plan"),
    ("modules.routers.trace_router", "trace_router", "traces"),
    ("modules.routers.share_router", "share_router", "share"),
    ("modules.routers.feedback_router", "feedback_router", "feedback"),
    ("modules.routers.auth_router", "auth_router", "auth"),
]
router_status = {}
for module_name, attr, tag in ROUTERS:
    try:
        app.include_router(getattr(importlib.import_module(module_name), attr), tags=[tag])
        router_status[tag] = {"loaded": True}
    except Exception as e:  # bad API key, database down, missing package
        router_status[tag] = {"loaded": False, "reason": public_reason(e)}
        logger.error("Router '%s' not loaded, its endpoints are unavailable. %s: %s", tag, type(e).__name__,
                     re.sub(r"sk-[A-Za-z0-9_*\-]+", "sk-***", str(e).splitlines()[0][:300] if str(e) else ""))


@app.get("/healthcheck")
async def healthcheck():
    healthy = all(s["loaded"] for s in router_status.values())
    try:
        model = llm.describe()
    except ValueError as e:  # a bad PLANZ_LLM_BASE_URL should show here, not only in the logs
        model = {"error": str(e)}
    return JSONResponse(status_code=200, content={"status": "OK" if healthy else "DEGRADED",
                                                  "routers": router_status, "llm": model,
                                                  "auth": auth.describe(),
                                                  "db_session": db_engine.describe(),
                                                  # Few-shot example indexes are built on first use.
                                                  "examples": common.selector_status()})


if __name__ == "__main__":
    api_key = config_manager.get("openai")["api_key"]
    if api_key:
        os.environ["OPENAI_API_KEY"] = api_key
    app_info = config_manager.get("app")
    uvicorn.run(app, host=app_info["host"], port=int(app_info["port"]))
