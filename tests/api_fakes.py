"""The chat and planner routers with their chains replaced, so API tests need no MySQL and no model."""
import sys
import types

from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import import_graph_module, import_skipping_init

ROUTERS = ("modules.routers.chat_router", "modules.routers.trial_router")


class FakeChain:
    calls = []  # (method, arguments), shared so a test can see what reached the chain

    def generate_id(self):
        return "conv-1"

    def generate_response(self, conversation_id, project_id, user_id, workspace_link, message):
        FakeChain.calls.append(("chat", message))
        return f"answer for project {project_id} user {user_id}"

    def generate_turn(self, conversation_id, project_id, user_id, workspace_link, message, choice=None,
                      accept_options=False):
        # Through generate_response, so a test that replaces that method still decides the answer.
        if choice is not None:
            FakeChain.calls.append(("choice", choice))
        return {"message": self.generate_response(conversation_id, project_id, user_id, workspace_link, message),
                "options": None}

    def report(self, project_id):
        FakeChain.calls.append(("report", project_id))
        return {"project": project_id}

    def suggest_event_with_intake(self, message, conversation_id):
        FakeChain.calls.append(("try", message))
        return {"response": "hello", "intake": None}

    def generate_description(self, task):
        FakeChain.calls.append(("description", task))
        return f"steps for {task}"


def chat_and_planner_app(monkeypatch, tmp_path) -> FastAPI:
    """Call forget_routers() when the test is done."""
    import modules.services.common as common
    from langchain_core.example_selectors import BaseExampleSelector

    class NoExamples(BaseExampleSelector):
        def add_example(self, example):
            return None

        def select_examples(self, input_variables):
            return []

    FakeChain.calls = []
    monkeypatch.setattr(common, "create_example_selector", lambda *a, **k: NoExamples())
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    import_graph_module("modules.services.graphs.event_schedule.event_planner")  # trial_router imports its error
    for name in ("base_chain", "trial_chain"):
        fake = types.ModuleType(f"modules.services.chain.{name}")
        fake.StreamingConversationChain = fake.TrialConversationChain = FakeChain
        monkeypatch.setitem(sys.modules, f"modules.services.chain.{name}", fake)
    forget_routers()
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.chat_router", "modules.routers").chat_router)
    app.include_router(import_skipping_init("modules.routers.trial_router", "modules.routers").trial_router)
    return app


def forget_routers():
    """The routers hold the fake chain; the next test must import them again."""
    for name in ROUTERS:
        sys.modules.pop(name, None)


def client(monkeypatch, tmp_path) -> TestClient:
    return TestClient(chat_and_planner_app(monkeypatch, tmp_path))
