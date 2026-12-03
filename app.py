import importlib
import logging
import os
import re

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from modules.services import llm
from utils.config import ConfigManager

logger = logging.getLogger(__name__)
# Read config without utils.settings, which connects to MySQL on import.
config_manager = ConfigManager(os.path.join(os.path.dirname(__file__), "utils", "config.yml"))

app = FastAPI()

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allows all origins
    allow_credentials=True,
    allow_methods=["*"],  # Allows all methods
    allow_headers=["*"],  # Allows all headers
)

# Each router is loaded on its own: chat needs MySQL and OpenAI, trial needs both too, plan needs neither.
# A router that fails to load is skipped and its reason is shown by /healthcheck.
ROUTERS = [
    ("modules.routers.trial_router", "trial_router", "trial"),
    ("modules.routers.chat_router", "chat_router", "chat"),
    ("modules.routers.plan_router", "plan_router", "plan"),
    ("modules.routers.trace_router", "trace_router", "traces"),
    ("modules.routers.share_router", "share_router", "share"),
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
                                                  "routers": router_status, "llm": model})


if __name__ == "__main__":
    api_key = config_manager.get("openai")["api_key"]
    if api_key:
        os.environ["OPENAI_API_KEY"] = api_key
    app_info = config_manager.get("app")
    uvicorn.run(app, host=app_info["host"], port=int(app_info["port"]))
