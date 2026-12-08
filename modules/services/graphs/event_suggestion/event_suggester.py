import json
import logging

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate, HumanMessagePromptTemplate, SystemMessagePromptTemplate
from langchain_community.vectorstores import FAISS
from langgraph.graph import StateGraph, END
from langgraph.graph.state import CompiledStateGraph

from modules.services.common import create_few_shot_prompt_template, create_example_selector
from modules.services.intake import assess_intake, check_form
from modules.services.llm import chat_model, embeddings
from modules.services.state_store import IntakeStore, merge_details
from modules.services.trace_store import model_name, traced
from utils.vn_parsing import is_sensitive_topic
from .models import PlannerState, QueryType, EventDetails
from .examples import event_extraction_examples
from .prompt import ROUTE_PROMPT, GENERAL_PROMPT, SENSITIVE_GENERAL_PROMPT, SENSITIVE_TONE_NOTE, \
    EVENT_EXTRACTION_PROMPT, EVENT_SUGGESTION_PROMPT

logger = logging.getLogger(__name__)


class EventSuggester:
    def __init__(self, MODEL_NAME, TEMPERATURE):
        # Details from earlier /try turns, keyed by conversation_id and kept across restarts.
        self.intake_store = IntakeStore()
        self.planner_workflow = self._create_workflow()
        self.llm = chat_model(MODEL_NAME, temperature=TEMPERATURE)
        self.EVENT_SUGGESTION_PROMPT_TEMPLATE = create_few_shot_prompt_template(
            create_example_selector(event_extraction_examples, embeddings, FAISS, 2, ["input"]),
            "User: {input}\nLanguage: {language}\nAI: {answer}",
            EVENT_SUGGESTION_PROMPT,
            "Extracted event details: {input}\nPlease respond in {language}\nAI:",
            ["input"]
        )

    def _create_workflow(self) -> CompiledStateGraph:
        """Create and compile the LangChain workflow as a graph."""
        # Graph definition
        planner_workflow = StateGraph(PlannerState)

        # Add nodes
        planner_workflow.add_node("classify_query", self.classify_query)
        planner_workflow.add_node("handle_general_query", self.handle_general_query)
        planner_workflow.add_node("extract_event_details", self.extract_event_details)
        planner_workflow.add_node("generate_event_suggestions", self.generate_event_suggestions)

        # Define edges
        planner_workflow.set_entry_point("classify_query")

        def get_query_type(state: PlannerState):
            return state.query_type

        planner_workflow.add_conditional_edges(
            "classify_query",
            get_query_type,
            {
                "GENERAL": "handle_general_query",
                "EVENT_RELATED": "extract_event_details"
            }
        )
        planner_workflow.add_edge("handle_general_query", END)
        planner_workflow.add_edge("extract_event_details", "generate_event_suggestions")
        planner_workflow.add_edge("generate_event_suggestions", END)

        return planner_workflow.compile()

    # Node functions
    def classify_query(self, state: PlannerState) -> PlannerState:
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(ROUTE_PROMPT),
            HumanMessagePromptTemplate.from_template("{question}")
        ])
        classification_chain = prompt | self.llm.with_structured_output(QueryType)
        with traced("intake", "classify", {"user_input": state.user_input}, subject_id=state.conversation_id,
                    model=model_name(self.llm), prompt=ROUTE_PROMPT) as span:
            response = classification_chain.invoke({"question": state.user_input})
            span.output = dict(response)
        state.query_type = dict(response).get("category")
        state.language = dict(response).get("language")
        # A follow-up like "300 khach" alone looks general; with an intake under way it belongs to the event.
        if state.query_type == "GENERAL" and state.previous_details:
            logger.info("Routing follow-up to EVENT_RELATED because this conversation already has event details")
            state.query_type = "EVENT_RELATED"
        return state

    def handle_general_query(self, state: PlannerState) -> PlannerState:
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(SENSITIVE_GENERAL_PROMPT if state.sensitive else GENERAL_PROMPT),
            HumanMessagePromptTemplate.from_template("{user_input}")
        ])
        with traced("intake", "general_answer", {"user_input": state.user_input, "sensitive": state.sensitive},
                    subject_id=state.conversation_id, model=model_name(self.llm),
                    prompt=SENSITIVE_GENERAL_PROMPT if state.sensitive else GENERAL_PROMPT) as span:
            response = self.llm(prompt.format_messages(user_input=state.user_input, language=state.language))
            span.output = response.content
        state.final_response = response.content
        return state

    def extract_event_details(self, state: PlannerState) -> PlannerState:
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(EVENT_EXTRACTION_PROMPT),
            HumanMessagePromptTemplate.from_template(
                "Extract exact details from: {user_input}\n"
                "Do not modify any specified values."
            )
        ])

        extraction_chain = prompt | self.llm.with_structured_output(EventDetails, method="function_calling")
        with traced("intake", "extract", {"user_input": state.user_input, "previous": state.previous_details},
                    subject_id=state.conversation_id, model=model_name(self.llm),
                    prompt=EVENT_EXTRACTION_PROMPT) as span:
            response = extraction_chain.invoke({"user_input": state.user_input})
            # Merge in code: values from earlier turns stay unless this turn gives a new one.
            state.event_details = merge_details(state.previous_details, dict(response))
            span.output = {"extracted": dict(response), "merged": state.event_details}
            span.check("has_purpose", bool(state.event_details.get("purpose")))
        logger.info(f"Event details after merge: {state.event_details}")
        return state

    def _suggestion_text(self, details: str, language: str) -> str:
        # prompt -> model -> text (LLMChain did the same and is gone from langchain 1.x)
        event_suggestor = self.EVENT_SUGGESTION_PROMPT_TEMPLATE | self.llm | StrOutputParser()
        return event_suggestor.invoke({"input": details, "language": language})

    def generate_event_suggestions(self, state: PlannerState) -> PlannerState:
        details = json.dumps(state.event_details, ensure_ascii=False)
        if state.sensitive:
            details = f"{details}\n{SENSITIVE_TONE_NOTE}"
        with traced("intake", "suggest", {"details": details, "language": state.language},
                    subject_id=state.conversation_id, model=model_name(self.llm),
                    prompt=EVENT_SUGGESTION_PROMPT) as span:
            text = self._suggestion_text(details, state.language)
            # The model suggests options; code makes sure the user's own values come back unchanged.
            form, checks = check_form(text, state.event_details)
            span.output = {"model": text, "form": form}
            for c in checks:
                span.check(c["name"], c["passed"], c.get("detail"))
        state.final_response = form
        return state

    def execute_workflow(self, user_input: str, conversation_id: str | None = None) -> str:
        return self.execute_with_intake(user_input, conversation_id)["response"]

    def execute_with_intake(self, user_input: str, conversation_id: str | None = None) -> dict:
        """The reply text plus, for event requests, what code concluded about the details so far."""
        previous = self.intake_store.load(conversation_id)
        # Tone is decided in code from the whole conversation, not left to the model.
        sensitive = is_sensitive_topic(user_input) or is_sensitive_topic(json.dumps(previous, ensure_ascii=False))
        ans = self.planner_workflow.invoke({
            "user_input": user_input,
            "conversation_id": conversation_id,
            "previous_details": previous or None,
            "sensitive": sensitive,
        })
        intake = None
        if ans.get("event_details"):
            self.intake_store.save(conversation_id, ans["event_details"])
            intake = assess_intake(ans["event_details"])
        return {"response": ans["final_response"], "intake": intake}
