import os
import uuid

from langchain_openai import ChatOpenAI

from modules.services.graphs import EventChatbot
from modules.services.log_files import move_file_logs
from modules.services.tools.weekly_reporter import report
from utils.settings import planz_db


# /chat model. gpt-6-luna answered 79% of 250 realistic chat messages right against 52% for gpt-4o-mini, at
# lower cost (Dec 2026); gpt-4o-mini shuts down on 2027-01-14. PLANZ_CHAT_MODEL overrides it.
DEFAULT_CHAT_MODEL = "gpt-6-luna"


class StreamingConversationChain:
    def __init__(self, model_name: str | None = None, temperature: float = 0.7):
        model_name = model_name or os.getenv("PLANZ_CHAT_MODEL", "").strip() or DEFAULT_CHAT_MODEL
        self.agent = EventChatbot(MODEL_NAME=model_name, database=planz_db)
        # The agent logs to sql_agent.log in the working directory; PLANZ_LOG_DIR moves it (see log_files.py).
        move_file_logs(self.agent.logger)
        self.thread_ids = set()

    def generate_response(self, conversation_id: str, project_id: str, user_id: int, workspace_link: str, message: str):
        return self.agent.execute_workflow(conversation_id, message, project_id, user_id, workspace_link)

    def generate_turn(self, conversation_id: str, project_id: str, user_id: int, workspace_link: str, message: str,
                      choice: dict | None = None, accept_options: bool = False) -> dict:
        """The answer and the options the user may pick from next (None when there are none). choice is a
        pick of the options the turn before offered; choices.Expired when they are no longer open."""
        out = self.agent.answer_with_details(conversation_id, message, project_id, user_id, workspace_link,
                                             choice=choice, draws_options=accept_options)
        return {"message": out["answer"], "options": out.get("options"), "picked": out.get("picked")}

    def generate_id(self) -> str:
        new_id = str(uuid.uuid4())
        while new_id in self.thread_ids:
            new_id = str(uuid.uuid4())
        self.thread_ids.add(new_id)
        return new_id

    @staticmethod
    def report(project_id: str):
        res = report(project_id, planz_db)
        return res
