import importlib
import logging
import os
import re

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from modules.services import auth, common, limits, llm
from utils import db_engine
from utils.config import ConfigManager

logger = logging.getLogger(__name__)
# Read config without utils.settings, which connects to MySQL on import.
config_manager = ConfigManager(os.path.join(os.path.dirname(__file__), "utils", "config.yml"))

app = FastAPI()

# Added first so it sits inside CORS: its 504 then carries the CORS headers too.
app.add_middleware(limits.DeadlineMiddleware)

# PLANZ_CORS_ORIGINS lists the origins a browser may call from; unset allows any origin, as before.
app.add_middleware(
    CORSMiddleware,
    allow_origins=auth.cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],  # Allows all methods
    allow_headers=["*"],  # Allows all headers
)



async def model_error_handler(request, exc):
    """A model that times out, is down or has a dead key: a clear status and message, not a bare 500."""
    found = llm.model_error(exc)
    if found is None:
        logger.exception("Model call failed with an error that is not an outage", exc_info=exc)
        return JSONResponse(status_code=500, content={"error": "internal_error", "message": "Something went wrong."})
    status_code, code, message = found
    logger.error("Model call failed: %s -> %s", type(exc).__name__, code)
    return JSONResponse(status_code=status_code, content={"error": code, "message": message})


try:
    import openai
    app.add_exception_handler(openai.APIError, model_error_handler)
except ImportError:  # the openai package comes with langchain-openai; without it no model can be called anyway
    pass
app.add_exception_handler(llm.FallbackFailed, model_error_handler)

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
]
router_status = {}
for module_name, attr, tag in ROUTERS:
    try:
        app.include_router(getattr(importlib.import_module(module_name), attr), tags=[tag])
        router_status[tag] = {"loaded": True}
    except Exception as e:  # bad API key, database down, missing package
        message = str(e).splitlines()[0][:300] if str(e) else ""
        # /healthcheck is public: never echo any part of a key, even a masked one.
        message = re.sub(r"sk-[A-Za-z0-9_*\-]+", "sk-***", message)
        reason = f"{type(e).__name__}: {message}"
        router_status[tag] = {"loaded": False, "reason": reason}
        logger.error("Router '%s' not loaded, its endpoints are unavailable. %s", tag, reason)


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
