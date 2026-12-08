import logging
from datetime import date, datetime

from langchain_community.vectorstores import FAISS
from langchain_core.output_parsers import PydanticOutputParser, StrOutputParser
from langchain_core.prompts import (ChatPromptTemplate, HumanMessagePromptTemplate, PromptTemplate,
                                    SystemMessagePromptTemplate)
from langgraph.graph import StateGraph, END, START
from langgraph.graph.state import CompiledStateGraph

from modules.services.check_messages import say
from modules.services.budget_fit import fit_schedule_to_budget, llm_pricer, llm_reviser
from modules.services.common import create_few_shot_prompt_template, create_example_selector
from modules.services.schedule_checks import CHECKS, fix_schedule, llm_fix_reviser, run_checks
from modules.services.schedule_ops import small_budget, TABLE_NAMES, apply_updates, recompute_totals, budget_check, find_budget_text, \
    resolve_event_date, attach_due_dates
from modules.services.state_store import make_checkpointer
from modules.services.trace_store import model_name, traced
from .examples import event_schedule_examples
from .models import ScheduleUpdateList, EventBudget, EventSummary, ScheduleTables, ScheduleState
from .prompt import UPDATE_PROMPT, BUDGET_RECOMMENDATION_PROMPT, EVENT_SUMMARY_PROMPT, SCHEDULE_GENERATION_PROMPT
from modules.services.llm import chat_model, embeddings
from utils.vn_parsing import detect_language, language_instruction

EVENT_SCHEDULE_PROMPT_TEMPLATE = create_few_shot_prompt_template(
    create_example_selector(event_schedule_examples, embeddings, FAISS, 1, ["input"]),
    "User: {input}\nAI: {answer}",
    SCHEDULE_GENERATION_PROMPT,
    "\nRespond by generating structured schedules based on the event details provided."
    "\nExtracted event details: {input}\nAI:",
    ["input"]
)


def _event_date(state) -> date | None:
    iso = (state.get("date_info") or {}).get("date")
    return date.fromisoformat(iso) if iso else None


def _lang(state) -> str | None:
    """The plan's language from what the user typed; check messages and the summary follow it."""
    return detect_language(state.get("event_details") or {})


class PlanNotFoundError(ValueError):
    """An edit arrived for a conversation that has no saved plan."""


def _numbered(table) -> str:
    """Show rows with their indexes so the model can name the row it edits."""
    return "\n".join(f"[{i}] {row}" for i, row in enumerate(table or []))


class EventPlanner:
    def __init__(self, MODEL_NAME, TEMPERATURE):
        # Persisted per conversation, so edits still find the plan after a restart.
        self.memory_saver = make_checkpointer()
        self.planner_workflow = self._create_workflow()
        self.llm = chat_model(MODEL_NAME, temperature=TEMPERATURE)

    def _create_workflow(self) -> CompiledStateGraph:
        # Define the graph
        workflow = StateGraph(ScheduleState)

        # Add nodes to the graph
        workflow.add_node("process_additional_info", self.process_update_info)
        workflow.add_node("apply_table_updates", self.apply_table_updates)

        workflow.add_node("recommend_new_budget", self.recommend_new_budget)
        workflow.add_node("summarize_event", self.summarize_event)
        workflow.add_node("generate_schedules", self.generate_schedules)
        workflow.add_node("check_schedule", self.check_schedule)
        workflow.add_node("fit_budget", self.fit_budget)

        # Set the entry point
        def determine_entry_point(state: ScheduleState):
            if state.get("additional_info"):
                return "process_additional_info"
            else:
                return "recommend_new_budget"

        workflow.add_conditional_edges(
            START,
            determine_entry_point,
            {
                "process_additional_info": "process_additional_info",
                "recommend_new_budget": "recommend_new_budget"
            }
        )

        # Define the edges of the graph
        workflow.add_edge("process_additional_info", "apply_table_updates")
        workflow.add_edge("apply_table_updates", END)

        workflow.add_edge("recommend_new_budget", "generate_schedules")
        workflow.add_edge("generate_schedules", "check_schedule")
        workflow.add_edge("check_schedule", "fit_budget")
        workflow.add_edge("fit_budget", "summarize_event")
        workflow.add_edge("summarize_event", END)

        return workflow.compile(checkpointer=self.memory_saver)

    def process_update_info(self, state: ScheduleState) -> ScheduleState:
        # Create a PydanticOutputParser
        output_parser = PydanticOutputParser(pydantic_object=ScheduleUpdateList)

        # Prepare the input for the LLM prompt
        prompt_input = {
            "before_event_day": _numbered(state["before_event_day"]),
            "on_event_day": _numbered(state["on_event_day"]),
            "after_event_day": _numbered(state["after_event_day"]),
            "additional_info": state["additional_info"],
            "format_instructions": output_parser.get_format_instructions()
        }

        # Create the prompt template
        prompt = PromptTemplate(
            template=UPDATE_PROMPT + "\n{format_instructions}",
            input_variables=["before_event_day", "on_event_day", "after_event_day", "additional_info"],
            partial_variables={"format_instructions": output_parser.get_format_instructions()}
        )

        # prompt -> model -> text (LLMChain did the same and is gone from langchain 1.x)
        chain = prompt | self.llm | StrOutputParser()

        with traced("schedule", "edit", {"additional_info": state["additional_info"]},
                    subject_id=state.get("conversation_id"), model=model_name(self.llm), prompt=UPDATE_PROMPT) as span:
            # Invoke the LLM and get output
            result = chain.invoke(prompt_input)
            span.output = result
            # Parse the output
            try:
                parsed_output = output_parser.parse(result)
                state["parsed_table_updates"] = parsed_output.updates
                span.check("parsed", True)
            except Exception as e:
                logging.error(f"Could not parse the edit as typed operations: {e}. Raw output: {result}")
                span.check("parsed", False, f"{type(e).__name__}: {e}")
                state["parsed_table_updates"] = []
                state["edit_problems"] = [
                    f"The edit could not be understood, nothing was changed ({type(e).__name__})."]
                return state

        state["edit_problems"] = []
        return state

    def apply_table_updates(self, state: ScheduleState) -> ScheduleState:
        tables, problems = apply_updates({name: state[name] for name in TABLE_NAMES},
                                         state.get("parsed_table_updates") or [])
        for name in TABLE_NAMES:
            state[name] = tables[name]
        state["edit_problems"] = (state.get("edit_problems") or []) + problems
        state["budget_check"] = budget_check(state.get("original_budget"), tables, _lang(state))
        state["budget_fit"] = None  # the revise loop runs on generated plans only; user edits are kept as given
        issues = run_checks(tables, event_date=_event_date(state))
        state["schedule_check"] = {"status": "issues_left" if issues else "ok", "issues": issues,
                                   "code_fixes": [], "rounds": [], "problems": [],
                                   "message": "Checked only; edits from the user are not revised."}
        # Clear the edit so the next full plan request in this conversation is not routed as an edit.
        state["additional_info"] = None
        state["parsed_table_updates"] = []
        logging.info(f"Applied edits, problems: {problems}")
        return state

    def recommend_new_budget(self, state: ScheduleState) -> ScheduleState:
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(BUDGET_RECOMMENDATION_PROMPT),
            HumanMessagePromptTemplate.from_template("{event_details}")
        ])
        budget_recommender = prompt | self.llm.with_structured_output(EventBudget)
        with traced("schedule", "budget_advice", state["event_details"], subject_id=state.get("conversation_id"),
                    model=model_name(self.llm), prompt=BUDGET_RECOMMENDATION_PROMPT) as span:
            response = dict(budget_recommender.invoke({"event_details": state["event_details"]}))
            span.output = response
        # The user's own budget text wins over whatever the model copied; the model's figure is advice only.
        user_budget = find_budget_text(state["event_details"])
        state["original_budget"] = user_budget or response["original_budget"]
        state["new_budget"] = response["new_budget"]
        state["estimate_low"] = response.get("estimate_low")
        state["currency"] = response["currency"]
        logging.info(f"Budget: user={user_budget!r}, model advice={response['new_budget']!r}")
        return state

    def generate_schedules(self, state: ScheduleState) -> ScheduleState:
        schedule_node = EVENT_SCHEDULE_PROMPT_TEMPLATE | self.llm.with_structured_output(ScheduleTables)
        user_budget = find_budget_text(state["event_details"])
        if user_budget:
            input_prompt = f"{state['event_details']}\nFixed budget (do not exceed or change): {user_budget}"
        elif state.get("new_budget"):
            input_prompt = f"{state['event_details']}\nEstimated budget (advice): {state['new_budget']}"
        else:
            input_prompt = f"{state['event_details']}"
        # Give the model the resolved solar date so its relative deadlines are anchored correctly.
        date_info = resolve_event_date(state["event_details"])
        state["date_info"] = date_info
        if date_info["date"]:
            c = date_info["candidates"][0]
            input_prompt += f"\nEvent date: {c['solar']} ({c['weekday']}, lunar {c['lunar']})"
        lang_line = language_instruction(detect_language(state["event_details"]))
        if lang_line:
            input_prompt += f"\n{lang_line}"
        with traced("schedule", "generate", {"input": input_prompt}, subject_id=state.get("conversation_id"),
                    model=model_name(self.llm), prompt=SCHEDULE_GENERATION_PROMPT) as span:
            schedules = dict(schedule_node.invoke({"input": input_prompt,
                                                   "current_date": datetime.now().strftime("%Y-%m-%d")}))
            span.output = schedules

            problems, empty, cell_problems = [], [], []
            for table_name in TABLE_NAMES:
                table, table_problems = recompute_totals(schedules.get(table_name))
                if len(table) <= 2:
                    empty.append(table_name)
                    problems.append(f"{table_name}: no tasks were generated")
                cell_problems.extend(f"{table_name}: {p}" for p in table_problems)
                state[table_name] = table
            problems.extend(cell_problems)

            # Budget check in code; the old flow overwrote the budget with the sum of model-made costs.
            tables = {name: state[name] for name in TABLE_NAMES}
            state["budget_check"] = budget_check(user_budget, tables, _lang(state))
            state["edit_problems"] = problems
            issues = run_checks(tables, event_date=_event_date(state))
            for check in CHECKS:
                found = [i["detail"] for i in issues if i["check"] == check]
                span.check(check, not found, "; ".join(found) or None)
            if user_budget:
                span.check("within_budget", state["budget_check"]["status"] == "within_budget",
                           state["budget_check"]["note"])
        return state

    def check_schedule(self, state: ScheduleState) -> ScheduleState:
        """Code fixes, then send what is still wrong back to the model for a few rounds."""
        tables, report = fix_schedule({name: state[name] for name in TABLE_NAMES}, llm_fix_reviser(self.llm),
                                      event_date=_event_date(state), trace_subject=state.get("conversation_id"),
                                      lang=_lang(state))
        for name in TABLE_NAMES:
            state[name] = tables[name]
        state["schedule_check"] = report
        if report["status"] != "ok" or report["code_fixes"]:
            state["edit_problems"] = (state.get("edit_problems") or []) + report["code_fixes"] + \
                [report["message"]] + report["problems"]
        return state

    def fit_budget(self, state: ScheduleState) -> ScheduleState:
        """Over budget: send the exact overage back to the model for a few rounds. Far under budget: one round
        to price tasks left at 0. Totals stay in code."""
        tables, report = fit_schedule_to_budget({name: state[name] for name in TABLE_NAMES},
                                                find_budget_text(state["event_details"]), llm_reviser(self.llm),
                                                trace_subject=state.get("conversation_id"),
                                                price_missing=llm_pricer(self.llm), lang=_lang(state))
        for name in TABLE_NAMES:
            state[name] = tables[name]
        state["budget_check"] = report["budget_check"]
        state["budget_fit"] = report
        if report["changes"]:
            # Budget cuts can break what the check step fixed; report it, do not loop again.
            check = state.get("schedule_check") or {}
            issues = run_checks(tables, event_date=_event_date(state))
            if issues:
                check.update(status="issues_left", issues=issues,
                             message=say("schedule_after_budget", _lang(state), "en", n=len(issues)))
                state["schedule_check"] = check
        if report["status"] in ("within_after_revision", "over_after_revision", "priced_after_revision") or \
                report["budget_check"].get("warning"):
            state["edit_problems"] = (state.get("edit_problems") or []) + [report["message"]] + report["problems"]
        small = small_budget(find_budget_text(state["event_details"]), state.get("estimate_low"), _lang(state))
        if small:
            # One coherent line instead of "within budget" next to an unexplained larger suggested budget.
            state["budget_check"] = {**state["budget_check"], "small_budget": small}
            state["edit_problems"] = (state.get("edit_problems") or []) + [small["message"]]
        return state

    def summarize_event(self, state: ScheduleState) -> ScheduleState:
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(EVENT_SUMMARY_PROMPT),
            HumanMessagePromptTemplate.from_template("{event_details}")
        ])

        check = state.get("budget_check") or {}
        input_prompt = (f"{state['event_details']}\n"
                        f"User budget: {state.get('original_budget')}\n"
                        f"Planned total: {check.get('planned_total')} ({check.get('note')})\n"
                        f"Suggested budget (advice only): {state.get('new_budget')}")
        small = check.get("small_budget")
        if small:
            input_prompt += f"\nBudget warning (say it in the summary): {small['message']}"
        lang_line = language_instruction(detect_language(state["event_details"]))
        if lang_line:
            input_prompt += f"\n{lang_line}"
        event_analysis_node = prompt | self.llm.with_structured_output(EventSummary)
        with traced("schedule", "summary", {"input": input_prompt}, subject_id=state.get("conversation_id"),
                    model=model_name(self.llm), prompt=EVENT_SUMMARY_PROMPT) as span:
            analysis = dict(event_analysis_node.invoke({"event_details": input_prompt}))
            span.output = analysis

        state["category"] = analysis["category"]
        state["command"] = analysis["command"]
        return state

    def execute_workflow(self, conversation_id: str, user_input: dict) -> dict:
        config = {"configurable": {"thread_id": conversation_id}}
        if "Additional information" in user_input:
            saved = self.planner_workflow.get_state(config).values or {}
            if not saved.get("before_event_day"):
                raise PlanNotFoundError(
                    f"No saved plan for conversation '{conversation_id}'. Generate a schedule before editing it.")
            ans = self.planner_workflow.invoke({"additional_info": user_input["Additional information"],
                                                "conversation_id": conversation_id}, config)
        else:
            ans = self.planner_workflow.invoke({"event_details": user_input, "additional_info": None,
                                                "conversation_id": conversation_id}, config)

        final_response = {
            "Command": ans.get("command"),
            "Category": ans.get("category"),
            "Currency": ans.get("currency"),
            "Before the event day": ans["before_event_day"],
            "On the event day": ans["on_event_day"],
            "After the event day": ans["after_event_day"],
            "Budget check": ans.get("budget_check"),
            # Rounds, changed lines, implausible cuts and, when still over, the lines to consider cutting.
            "Budget fit": ans.get("budget_fit"),
            # Code fixes, revision rounds and any issue still left (unreadable deadline, task already due, ...).
            "Schedule check": ans.get("schedule_check"),
            # Absolute dates computed in code; when the event date is unclear, pick one of "Event date" candidates.
            "Event date": ans.get("date_info"),
            "Due dates": attach_due_dates({name: ans[name] for name in TABLE_NAMES},
                                          (ans.get("date_info") or {}).get("date")),
            "Notes": list(dict.fromkeys(ans.get("edit_problems") or [])),  # each check round may repeat a note
        }
        return final_response
