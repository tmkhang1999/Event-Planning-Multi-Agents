import os

from modules.services.chain.base_chain import StreamingConversationChain
from modules.services.graphs import EventSuggester, EventPlanner
from modules.services.tools import BudgetCategorizer, DependencyDetector, DescriptionGenerator


# Planning model. On the 6 plan_quality cases gpt-6-luna read every budget right (gpt-4o-mini misread
# "1tr5 moi mam, 5 mam" as 1.5tr), kept the user's language and passed all 5 live checks, at about
# $0.0007 per plan (Dec 2026). gpt-4o-mini shuts down on 2027-01-14. PLANZ_PLAN_MODEL overrides it.
DEFAULT_PLAN_MODEL = "gpt-6-luna"


class TrialConversationChain(StreamingConversationChain):
    def __init__(self, model_name: str | None = None, temperature: float = 0.7):
        model_name = model_name or os.getenv("PLANZ_PLAN_MODEL", "").strip() or DEFAULT_PLAN_MODEL
        super().__init__(model_name, temperature)
        self.thread_ids = set()
        self.event_suggester = EventSuggester(MODEL_NAME=model_name, TEMPERATURE=0.3)
        self.event_planner = EventPlanner(MODEL_NAME=model_name, TEMPERATURE=temperature)
        self.budget_categorizer = BudgetCategorizer(MODEL_NAME=model_name, TEMPERATURE=temperature)
        self.dependency_detector = DependencyDetector(MODEL_NAME=model_name, TEMPERATURE=temperature)
        self.description_generator = DescriptionGenerator(MODEL_NAME=model_name, TEMPERATURE=temperature)

    def suggest_event(self, message: str, conversation_id: str | None = None) -> str:
        return self.event_suggester.execute_workflow(message, conversation_id)

    def suggest_event_with_intake(self, message: str, conversation_id: str | None = None) -> dict:
        return self.event_suggester.execute_with_intake(message, conversation_id)

    def generate_schedule(self, conversation_id: str, event_details: dict) -> dict:
        return self.event_planner.execute_workflow(conversation_id=conversation_id, user_input=event_details)

    def generate_description(self, message: str) -> str:
        return self.description_generator.execute(user_input=message)

    def detect_dependency(self, message: str) -> str:
        return self.dependency_detector.execute(user_input=message)

    def categorize_budget(self, message: str) -> str:
        return self.budget_categorizer.execute(user_input=message)
