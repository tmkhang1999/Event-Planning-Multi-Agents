"""A local chat server on a sample event, for trying the chat by hand (the options page in demo/chat).

The real POST /chat endpoint and the real chat code run on a SQLite copy of a test event, so no MySQL is
needed. Every message calls the paid chat model (about 0.002 USD a message on gpt-6-luna), so the server
stops answering once CHAT_SERVER_MAX_USD is spent. Run from the repo root:

  REAL_DATA=dev2 E2E_MODEL=gpt-6-luna E2E_PRICE=0.10,0.50 venv/bin/python tests/realistic/chat_server.py

then open http://127.0.0.1:8765/demo/ , switch Mock off, and use project_id 7 with one of the user ids the
server prints. It listens on this machine only and has no sign-in: do not expose it.

  REAL_DATA            the event (see real_db.py); default dev
  E2E_MODEL, E2E_PRICE the chat model and its USD prices per 1M tokens (input,output), as in e2e_real.py
  CHAT_SERVER_PORT     default 8765
  CHAT_SERVER_MAX_USD  spend cap for this run, default 0.20
"""
import os
import sys
import tempfile
import threading
import types
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from real_db import REPO, make_real_db  # noqa: E402  (puts the repo and tests/ on sys.path)

DEMO_DIR = REPO / "demo" / "chat"


class LocalChain:
    """What the chat router needs from the production chain, on the sample database, with a spend cap."""

    def __init__(self, bot, price_in: float, price_out: float, cap: float):
        self.agent, self.price_in, self.price_out, self.cap = bot, price_in, price_out, cap
        self.spent, self._lock = 0.0, threading.Lock()

    def generate_id(self) -> str:
        return str(uuid.uuid4())

    def generate_turn(self, conversation_id, project_id, user_id, workspace_link, message, choice=None,
                      accept_options=False) -> dict:
        from fastapi import HTTPException
        from langchain_community.callbacks import get_openai_callback
        if self.spent >= self.cap:
            raise HTTPException(status_code=503, detail=f"This test server's spend cap is reached "
                                                        f"(${self.spent:.3f} of ${self.cap:.2f}). Restart it "
                                                        "with a higher CHAT_SERVER_MAX_USD to go on.")
        with get_openai_callback() as used:
            out = self.agent.answer_with_details(conversation_id, message, project_id, user_id, workspace_link,
                                                 choice=choice, draws_options=accept_options)
        cost = (used.prompt_tokens * self.price_in + used.completion_tokens * self.price_out) / 1e6
        with self._lock:
            self.spent += cost
        path = (out.get("trace") or {}).get("path")
        print(f"turn: path={path} options={bool(out.get('options'))} cost=${cost:.4f} total=${self.spent:.3f}",
              flush=True)
        return {"message": out["answer"], "options": out.get("options"), "picked": out.get("picked")}

    def generate_response(self, conversation_id, project_id, user_id, workspace_link, message):
        return self.generate_turn(conversation_id, project_id, user_id, workspace_link, message)["message"]

    def report(self, project_id):
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="The local chat server has no report.")


def build_app():
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from conftest import import_graph_module, import_skipping_init

    tmp = Path(tempfile.mkdtemp(prefix="planz_chat_"))
    # Conversations of this run live in a temp file, never in the real state database.
    os.environ["PLANZ_STATE_DB"] = str(tmp / "state.sqlite")
    os.environ.setdefault("PLANZ_AUTH_MODE", "off")
    db, people = make_real_db(tmp / "event.sqlite")
    event_sql = import_graph_module("modules.services.graphs.event_database.event_sql")
    memory = import_graph_module("modules.services.graphs.event_database.memory")
    model = os.getenv("E2E_MODEL", "gpt-4o-mini")
    price_in, price_out = (float(x) for x in os.getenv("E2E_PRICE", "0.15,0.6").split(","))
    cap = float(os.getenv("CHAT_SERVER_MAX_USD", "0.20"))
    bot = event_sql.EventChatbot(model, db, memory=memory.ConversationMemory(str(tmp / "chat.sqlite")))
    chain = LocalChain(bot, price_in, price_out, cap)
    # The router builds its chain at import; give it this one instead of the MySQL one.
    fake = types.ModuleType("modules.services.chain.base_chain")
    fake.StreamingConversationChain = lambda *a, **k: chain
    sys.modules["modules.services.chain.base_chain"] = fake
    router = import_skipping_init("modules.routers.chat_router", "modules.routers").chat_router

    app = FastAPI(title="PlanZ chat (local sample event)")
    app.include_router(router)
    if DEMO_DIR.is_dir():
        app.mount("/demo", StaticFiles(directory=str(DEMO_DIR), html=True), name="demo")
    else:
        print(f"No test page at {DEMO_DIR}; only POST /chat is served.", flush=True)
    print(f"model {model}, prices {price_in}/{price_out} USD per 1M tokens, spend cap ${cap:.2f}")
    print("project_id 7; user_id is one of: "
          + ", ".join(f"{uid} {name}" for name, uid in sorted(people.items(), key=lambda x: x[1])[:12])
          + (f" ... ({len(people)} people)" if len(people) > 12 else ""), flush=True)
    return app


if __name__ == "__main__":
    import uvicorn
    if not os.getenv("OPENAI_API_KEY") and not os.getenv("PLANZ_LLM_API_KEY"):
        print("No OPENAI_API_KEY in the environment: every message will fail at the model call.", file=sys.stderr)
    port = int(os.getenv("CHAT_SERVER_PORT", "8765"))
    print(f"http://127.0.0.1:{port}/demo/  (this machine only)", flush=True)
    uvicorn.run(build_app(), host="127.0.0.1", port=port, log_level="warning")
