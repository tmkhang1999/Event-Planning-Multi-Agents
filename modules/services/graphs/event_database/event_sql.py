"""Chat about one PlanZ project: the model writes SQL, code checks it, the database answers.

Flow: resolve the question against recent history (skipped on the first turn) -> classify -> pick a fixed
query (chat_tools; PLANZ_CHAT_TOOLS=off skips it) -> if none fits, generate SQL -> check it in code (sql_guard: one read-only SELECT, allowed tables, this project only, LIMIT) -> run it.
A query that fails the checks or the database goes back to the model with the exact reason, up to
max_attempts times; then the user gets a plain error. Each model step and each run is traced ('chat').
"""
import html
import json
import logging
import os
import re
from types import SimpleNamespace

import sqlglot
from langchain_core.prompts import PromptTemplate, ChatPromptTemplate, SystemMessagePromptTemplate, HumanMessagePromptTemplate
from langchain_community.vectorstores import FAISS
from langgraph.graph import StateGraph, END
from langgraph.graph.state import CompiledStateGraph

from modules.services import common
from modules.services.common import create_few_shot_prompt_template
from modules.services.trace_store import model_name, traced
from . import capabilities, chat_action, chat_tools, checks, choices, grounding, html_safe, overview, query_builder, semantic
from .examples import sql_examples
from .memory import ConversationMemory
from .models import ClassificationOutput, QueryResponse, Query, QuestionType, SQLState, SchemaRelevance
from .prompt import *
from .sql_guard import (GUARD_CHECKS, MAX_ROWS, check_sql, cut_rows, parse_project_id, scope_rules,
                        table_columns, view_sql, visible_columns)
from .value_hints import TEXT_COLUMNS, named_values, suggest
from modules.services.llm import chat_model, embeddings, schema_reasoning_model
from utils.vn_parsing import detect_language

NAMES_SQL = ("SELECT DISTINCT u.first_name, u.last_name FROM planz_users u "
             "JOIN planz_tasks t ON u.id = t.assigned_to WHERE t.project_id = :project_id")
BUDGET_TITLES_SQL = "SELECT title FROM planz_budgets WHERE project_id = :project_id ORDER BY title"
# People of a project are the ones with tasks in it; planz_users itself has no project column.
USER_VALUES_SQL = ("SELECT DISTINCT {column} FROM planz_users WHERE id IN "
                   "(SELECT assigned_to FROM planz_tasks WHERE project_id = :project_id) LIMIT 500")
TABLE_VALUES_SQL = "SELECT DISTINCT {column} FROM {table} WHERE project_id = :project_id LIMIT 500"


def answer_language(lang) -> str:
    """The answer prompt's language line. Decided in code: on real chats the model answered a third of
    Vietnamese questions in English when left to pick."""
    if lang == "vi":
        return "Write the whole answer in Vietnamese with full diacritics (the user wrote Vietnamese, maybe without accents)."
    if lang == "en":
        return "Write the whole answer in English."
    return "Write the answer in the language of the user's question."


SUBJECT_TYPE = {"tasks": QuestionType.TASK_REQUEST, "people": QuestionType.TASK_REQUEST,
                "milestones": QuestionType.MILESTONE_REQUEST, "event": QuestionType.GENERAL_REQUEST,
                "budgets": QuestionType.BUDGET_REQUEST, "expenses": QuestionType.BUDGET_REQUEST}
TOPIC_TYPE = {"tasks": QuestionType.TASK_REQUEST, "budget": QuestionType.BUDGET_REQUEST}
KIND_TYPE = {"task": QuestionType.TASK_REQUEST, "expense": QuestionType.BUDGET_REQUEST,
             "category": QuestionType.BUDGET_REQUEST, "milestone": QuestionType.MILESTONE_REQUEST}


def chat_flow() -> str:
    """'action' (one decision step with structured state, the default) or 'legacy' (rewrite, classify, pick)."""
    flow = os.getenv("PLANZ_CHAT_FLOW", "action").strip().lower()
    if flow not in ("action", "legacy"):
        raise ValueError(f"PLANZ_CHAT_FLOW={flow!r}; use action or legacy")
    return flow


def sql_only(text: str) -> str:
    """The SQL inside a model's statement field. Local models often write prose there, or prose then the query;
    the query is kept, and prose with no query is returned as is so the guard rejects it with a reason."""
    text = text.strip()
    fenced = re.search(r"```(?:sql)?\s*(.+?)```", text, re.S | re.I)
    if fenced:
        text = fenced.group(1).strip()
    if re.match(r"(SELECT|WITH)\b", text, re.I):
        return text
    found = re.search(r"\b(SELECT|WITH)\b\s.+", text, re.S | re.I)
    return found.group(0).strip() if found and re.search(r"\bFROM\b", found.group(0), re.I) else text


def db_error_for_model(error: Exception, database=None) -> str:
    """What the model needs to fix its query: the driver's message, nothing else.
    SQLAlchemy's text also holds the statement that ran (ours, with the views that limit it to the project)
    and a help link, and MySQL names the database in front of a table; the full text is in the log."""
    text = str(getattr(error, "orig", None) or error)
    text = re.split(r"\n\[SQL: |\n\(Background on this error", text)[0]
    name = getattr(getattr(getattr(database, "_engine", None), "url", None), "database", None)
    if name and isinstance(name, str):
        text = re.sub(rf"`?{re.escape(name)}`?\.", "", text)
    return " ".join(text.split())[:300]


class EventChatbot:
    def __init__(self, MODEL_NAME, database, tables=None, memory: ConversationMemory | None = None):
        """tables: tables the model may query; defaults to the tables the SQLDatabase was opened with."""
        self.database = database
        offered = list(tables or database.get_usable_table_names())
        # How model-written SQL reads each table (sql_guard.SCOPE), fitted to the real columns. A table with
        # no rule cannot be limited to one project: it is not offered to the model and the guard refuses it.
        self.columns = table_columns(database, offered)
        self.scope = scope_rules(self.columns)
        self.tables = [t for t in offered if t in self.scope]
        self.memory = memory or ConversationMemory()
        self.sql_workflow = self._create_workflow()
        self.sql_only_workflow = self._create_sql_workflow()
        self.logger = self._setup_logging()
        closed = sorted(set(offered) - set(self.tables))
        if closed:
            self.logger.warning(f"Tables closed to model-written SQL (no rule limits them to one project): {closed}")

        self.MAX_ATTEMPTS_DEFAULT = 3
        self.MAX_REVISIONS = 2  # action-step revisions after an observation (checks.py)
        self.CONTEXT_WINDOW = 5
        self.INVALID_QUESTION_ERROR = "The question is not related to the database schema"
        self.MAX_ATTEMPTS_ERROR = "Maximum number of attempts reached without success"
        self.INVALID_PROJECT_ERROR = "Sorry, I cannot read the project id of this chat. Please reopen the project."
        self.FAILED_ERROR = "Sorry, something went wrong while answering. Please try again."

        # Looked up on the module at call time so tests can swap in a selector without embeddings.
        self.example_selector = common.create_example_selector(
            sql_examples, embeddings, FAISS, 3, ["input", "project_id"])

        self.classify_llm = chat_model(MODEL_NAME, temperature=0.3, role="fast", verbose=True)
        self.tool_llm = chat_model(MODEL_NAME, temperature=0, role="fast", verbose=True)
        self.query_llm = chat_model(MODEL_NAME, temperature=0, role="sql", verbose=True)
        self.schema_llm = chat_model(MODEL_NAME, temperature=0.5, role="fast", verbose=True)
        self.answer_llm = chat_model(MODEL_NAME, temperature=0.5, verbose=True)
        # The action step with a little reasoning (gpt-6 only, as a JSON schema; None elsewhere): it picks
        # the kind of action better and asks back far less on clear messages. PLANZ_CHAT_ACT_EFFORT=none
        # turns it off; a failed call falls back to tool_llm.
        self.act_llm = schema_reasoning_model(
            MODEL_NAME, (os.getenv("PLANZ_CHAT_ACT_EFFORT") or "low").strip().lower(), verbose=True)
        # Reads a few candidate items and answers from one (lookup): no variety wanted, so temperature 0.
        self.read_llm = chat_model(MODEL_NAME, temperature=0, verbose=True)

    def _create_workflow(self) -> CompiledStateGraph:
        workflow = StateGraph(SQLState)
        workflow.add_node("resolve_question", self.resolve_question)
        workflow.add_node("classify", self.classify)
        workflow.add_node("pick_tool", self.pick_tool)
        workflow.add_node("generate_query", self.generate_query)
        workflow.add_node("execute_query", self.execute_query)
        workflow.add_node("select_relevant_schemas", self.select_relevant_schemas)
        workflow.add_node("generate_answer", self.generate_answer)

        def should_process_query(state: SQLState):
            return "direct_answer" if state["question_type"] == QuestionType.NON_PROJECT else "pick_tool"

        def tool_answered(state: SQLState):
            return "generate_answer" if state.get("tool") else "generate_query"

        def should_retry_query(state: SQLState):
            # error_message is set only when the attempts are used up; then the answer step reports it.
            if state["current_query"].is_valid or state.get("error_message"):
                return "generate_answer"
            return "retry_query"

        workflow.set_entry_point("resolve_question")
        workflow.add_edge("resolve_question", "classify")
        workflow.add_conditional_edges("classify", should_process_query,
                                       {"direct_answer": "generate_answer", "pick_tool": "pick_tool"})
        workflow.add_conditional_edges("pick_tool", tool_answered,
                                       {"generate_answer": "generate_answer", "generate_query": "generate_query"})
        workflow.add_edge("generate_query", "execute_query")
        workflow.add_conditional_edges("execute_query", should_retry_query,
                                       {"generate_answer": "generate_answer", "retry_query": "select_relevant_schemas"})
        workflow.add_edge("select_relevant_schemas", "generate_query")
        workflow.add_edge("generate_answer", END)
        return workflow.compile()

    def _create_sql_workflow(self) -> CompiledStateGraph:
        """Text-to-SQL and the answer only: the action step has already decided that SQL must be written."""
        workflow = StateGraph(SQLState)
        workflow.add_node("generate_query", self.generate_query)
        workflow.add_node("execute_query", self.execute_query)
        workflow.add_node("select_relevant_schemas", self.select_relevant_schemas)
        workflow.add_node("generate_answer", self.generate_answer)

        def should_retry_query(state: SQLState):
            if state["current_query"].is_valid or state.get("error_message"):
                return "generate_answer"
            return "retry_query"

        workflow.set_entry_point("generate_query")
        workflow.add_edge("generate_query", "execute_query")
        workflow.add_conditional_edges("execute_query", should_retry_query,
                                       {"generate_answer": "generate_answer", "retry_query": "select_relevant_schemas"})
        workflow.add_edge("select_relevant_schemas", "generate_query")
        workflow.add_edge("generate_answer", END)
        return workflow.compile()

    @staticmethod
    def _setup_logging(log_file: str = 'sql_agent.log') -> logging.Logger:
        logger = logging.getLogger(__name__)
        logger.setLevel(logging.INFO)

        from logging.handlers import RotatingFileHandler
        file_handler = RotatingFileHandler(log_file, maxBytes=10 * 1024 * 1024, backupCount=5)
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))

        # Replace earlier handlers to avoid duplicates; close them so their files are not left open.
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)
        logger.addHandler(file_handler)
        return logger

    def resolve_question(self, state: SQLState) -> SQLState:
        """Rewrite a follow-up ('only the late ones') into a full question. No history, no model call."""
        question = state["current_question"]
        history = state.get("history_context") or ""
        state["original_question"] = question
        if not history.strip():
            return state

        prompt = PromptTemplate(template=CONTEXT_RESOLUTION_PROMPT, input_variables=["history", "question"])
        try:
            with traced("chat", "resolve", {"question": question, "history": history},
                        subject_id=state.get("conversation_id"), model=model_name(self.answer_llm),
                        prompt=CONTEXT_RESOLUTION_PROMPT) as span:
                resolved = self.answer_llm.invoke(prompt.format(history=history, question=question)).content.strip()
                span.output = resolved
        except Exception as e:
            self.logger.error(f"Question resolution failed, using the question as asked: {e}")
            return state
        if resolved:
            state["current_question"] = resolved
        self.logger.info(f"1. Resolved question: {state['current_question']!r} (asked: {question!r})")
        return state

    def classify(self, state: SQLState) -> SQLState:
        state["current_query"] = None
        state["attempts"] = 0
        state["error_message"] = None
        state["values_checked"] = False

        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(CLASSIFICATION_PROMPT),
            HumanMessagePromptTemplate.from_template("Previous conversation:\n{history}\n\nCurrent question: {input}"),
        ])
        classifier = prompt | self.classify_llm.with_structured_output(ClassificationOutput, method="function_calling")
        with traced("chat", "classify", {"question": state["current_question"]},
                    subject_id=state.get("conversation_id"), model=model_name(self.classify_llm),
                    prompt=CLASSIFICATION_PROMPT) as span:
            response = dict(classifier.invoke({"input": state["current_question"],
                                               "history": state.get("history_context") or ""}))
            span.output = {k: getattr(v, "value", v) for k, v in response.items()}

        state["question_type"] = response.get("question_type")
        state["answer"] = response.get("answer")
        state["requires_clarification"] = response.get("requires_clarification")
        state["suggested_clarification"] = response.get("suggested_clarification")
        self.logger.info(f"2. Question type: {state['question_type']}")
        return state

    def pick_tool(self, state: SQLState) -> SQLState:
        """Answer with the query builder (or the older fixed queries when PLANZ_CHAT_BUILDER=off); any failure
        falls back to text-to-SQL with the reason logged."""
        state["tool"], state["tool_note"], state["tool_matched"] = None, None, None
        if os.getenv("PLANZ_CHAT_TOOLS", "on").lower() in ("off", "0", "false", "no"):
            return state
        if os.getenv("PLANZ_CHAT_BUILDER", "on").lower() not in ("off", "0", "false", "no"):
            return self._build_query(state)
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(chat_tools.TOOL_PROMPT),
            HumanMessagePromptTemplate.from_template("Question: {question}"),
        ])
        try:
            user_id = int(state.get("user_id")) if str(state.get("user_id") or "").strip().isdigit() else None
            with traced("chat", "pick_tool", {"question": state["current_question"]},
                        subject_id=state.get("conversation_id"), model=model_name(self.tool_llm),
                        prompt=chat_tools.TOOL_PROMPT) as span:
                choice = (prompt | self.tool_llm.with_structured_output(chat_tools.ToolChoice)).invoke(
                    {"question": state["current_question"]})
                choice, dropped = chat_tools.ground(choice, state["current_question"])
                span.check("fields_grounded", not dropped, f"dropped fields the question does not mention: {dropped}")
                span.output = choice.model_dump()
                unused = chat_tools.unused_fields(choice) if choice.tool != "none" else []
                span.check("fields_fit", not unused, f"{choice.tool} cannot use {unused}; text-to-SQL answers instead")
                if unused:
                    return state
                scope = chat_tools.out_of_scope(choice, state["current_question"]) if choice.tool != "none" else None
                span.check("in_scope", scope is None, f"{scope}; text-to-SQL answers instead")
                if scope:
                    return state
                if choice.tool == "none":
                    return state
                result = chat_tools.run_tool(choice, self.database, project_id=state["project_id"], user_id=user_id,
                                             workspace_link=state.get("workspace_link") or "")
                span.check("names_matched", result["note"] is None, result["note"])
                span.output = {**choice.model_dump(), "matched": result["matched"], "rows": len(result["rows"])}
                if result["note"]:
                    # A name this project does not have ('hoa' for the Flowers expense): text-to-SQL can still
                    # find it, and its zero-row lookup suggests close values; a fixed query can only say no.
                    return state
        except Exception as e:
            self.logger.error(f"Tool step failed, using text-to-SQL: {e}")
            return state
        state["tool"], state["tool_note"], state["tool_matched"] = choice.tool, result["note"], result["matched"]
        state["current_query"] = Query(statement=result["sql"], reasoning=f"Fixed query '{choice.tool}'",
                                       result=result["rows"], is_valid=True)
        self.logger.info(f"3. Answered by tool {choice.tool} ({len(result['rows'])} rows)")
        return state

    def _build_query(self, state: SQLState) -> SQLState:
        """One QuerySpec from the model, SQL from code. A name the project does not have, or one that matches
        several people, is answered with that note (the answer asks back) instead of guessed."""
        project_id = state["project_id"]
        try:
            user_id = int(state.get("user_id")) if str(state.get("user_id") or "").strip().isdigit() else None
            values = query_builder.project_values(self.database, project_id)
            system = query_builder.prompt_text(values, query_builder.today_of(self.database))
            prompt = ChatPromptTemplate.from_messages([("system", "{system}"), ("human", "Question: {question}")])
            with traced("chat", "build_query", {"question": state["current_question"]},
                        subject_id=state.get("conversation_id"), model=model_name(self.tool_llm),
                        prompt=query_builder.PROMPT) as span:
                spec = (prompt | self.tool_llm.with_structured_output(query_builder.QuerySpec)).invoke(
                    {"system": system, "question": state["current_question"]})
                span.output = spec.model_dump()
                unsupported = re.sub(r"[^a-z]", "", (spec.unsupported or "").lower()) not in ("", "none", "null", "na")
                span.check("supported", spec.subject != "none" and not unsupported,
                           f"subject {spec.subject}, unsupported: {spec.unsupported!r}; text-to-SQL answers instead")
                if spec.subject == "none" or unsupported:
                    return state
                result = query_builder.run(spec, self.database, values, project_id=project_id, user_id=user_id,
                                           workspace_link=state.get("workspace_link") or "")
                span.check("names_matched", result["note"] is None, result["note"])
                span.output = {**spec.model_dump(), "matched": result["matched"], "rows": len(result["rows"])}
                if result["note"] and "could be" not in result["note"]:
                    return state  # unknown name: text-to-SQL may still find it, and suggests close values
        except Exception as e:
            self.logger.error(f"Query builder failed, using text-to-SQL: {type(e).__name__}: {e}")
            return state
        state["tool"], state["tool_note"], state["tool_matched"] = f"builder:{spec.subject}", result["note"], result["matched"]
        state["current_query"] = Query(statement=result["sql"] or "", reasoning=f"Query builder: {spec.model_dump(exclude_defaults=True)}",
                                       result=result["rows"], is_valid=True)
        self.logger.info(f"3. Answered by the query builder ({spec.subject}, {len(result['rows'])} rows)")
        return state

    def _lookup(self, sql: str, project_id: int) -> str:
        """Names or budget titles for the prompt; a failed lookup is logged and the query still gets written."""
        try:
            return str(self.database.run(sql, parameters={"project_id": project_id}))
        except Exception as e:
            self.logger.error(f"Lookup for the prompt failed ({sql.split()[3]}): {e}")
            return "unavailable (lookup failed)"

    def generate_query(self, state: SQLState) -> SQLState:
        attempts = state.get("attempts", 0)
        max_attempts = state.get("max_attempts", self.MAX_ATTEMPTS_DEFAULT)
        self.logger.info(f"3. Generating query, attempt {attempts + 1} of {max_attempts}")

        question_type = state["question_type"]
        project_id = state["project_id"]
        current_query = state.get("current_query")
        table_names = ", ".join(self.tables)

        if not current_query:
            if question_type == QuestionType.TASK_REQUEST:
                instructions = GENERATE_PROMPT + TASK_PROMPT.format(list_names=self._lookup(NAMES_SQL, project_id))
            elif question_type == QuestionType.BUDGET_REQUEST:
                instructions = GENERATE_PROMPT + BUDGET_PROMPT.format(
                    budget_categories=self._lookup(BUDGET_TITLES_SQL, project_id))
            else:
                instructions = GENERATE_PROMPT
            instructions = instructions.format(table_names=table_names)
        else:
            instructions = FIX_PROMPT.format(info=state.get("tables_info") or "unavailable",
                                             error_info=current_query.error_info, table_names=table_names)
        instructions += query_builder.DATA_RULES + self._calendar_text(state.get("milestone_dates"))
        if state.get("sql_context"):
            # Kept out of the question itself: the examples are chosen by the question's wording.
            instructions += "\nContext of this question:\n" + state["sql_context"] + "\n"
        # The prefix is formatted again with the examples; braces from DB rows or SQL must stay literal.
        instructions = instructions.replace("{", "{{").replace("}", "}}") + EXAMPLE_PROMPT

        template = create_few_shot_prompt_template(
            self.example_selector,
            "User input: {input}\nProject ID: {project_id}\nSQL query: {query}",
            instructions,
            "\nQuestion: {input}\nProject ID: {project_id}",
            ["input", "project_id", "user_id", "workspace_link", "s", " "]
        )
        generator = template | self.query_llm.with_structured_output(QueryResponse)
        with traced("chat", "generate_query", {"question": state["current_question"], "attempt": attempts + 1,
                                                "fixing": current_query.error if current_query else None},
                    subject_id=state.get("conversation_id"), model=model_name(self.query_llm),
                    prompt=FIX_PROMPT if current_query else GENERATE_PROMPT) as span:
            response = dict(generator.invoke({
                "input": state["current_question"],
                "project_id": str(project_id),  # the example selector joins its inputs as text
                "user_id": state["user_id"],
                "workspace_link": state["workspace_link"],
                "s": "",
                " ": ""
            }))
            span.output = response

        state["current_query"] = Query(statement=sql_only(response.get("statement") or ""),
                                       reasoning=response.get("reasoning") or "")
        self.logger.info(f"Generated query: {state['current_query'].statement}")
        return state

    def execute_query(self, state: SQLState) -> SQLState:
        attempts = state.get("attempts", 0)
        max_attempts = state.get("max_attempts", self.MAX_ATTEMPTS_DEFAULT)
        query = state["current_query"]
        self.logger.info(f"4. Executing query, attempt {attempts + 1} of {max_attempts}")

        guard = check_sql(query.statement, project_id=state["project_id"], allowed_tables=self.tables,
                          rules=self.scope, columns=self.columns)
        error = None
        with traced("chat", "execute_query", {"sql": query.statement, "attempt": attempts + 1},
                    subject_id=state.get("conversation_id")) as span:
            failed = {p["check"]: p["detail"] for p in guard["problems"]}
            for name in GUARD_CHECKS:
                span.check(name, name not in failed, failed.get(name))
            if guard["ok"]:
                try:
                    # run_sql reads every table through its view of this project; sql is the model's own text
                    query.result = self.database._execute(guard["run_sql"])
                    query.statement = guard["sql"]
                    span.check("runs", True)
                    span.output = {"rows": len(query.result), "added_limit": guard["added_limit"]}
                    self._count_behind_limit(state, guard, query)
                    hints = self._value_hints(state, query) if not query.result else []
                    span.check("named_values_found", not hints,
                               "; ".join(f"{h['value']} -> {h['closest']}" for h in hints) or None)
                    if hints:
                        error = "value_not_found: the query ran but returned 0 rows. " + "; ".join(
                            f"{h['table']}.{h['column']} = '{h['value']}' matches nothing in this project, "
                            f"closest: {', '.join(repr(c) for c in h['closest'])}" for h in hints) + \
                            ". If one of these is what the user meant, use it; keep everything else."
                except Exception as e:  # the database's own error goes back to the model, cut down
                    self.logger.error(f"Database error on the checked query: {type(e).__name__}: {e}")
                    error = f"database error: {db_error_for_model(e, self.database)}"
                    span.check("runs", False, error[:500])
            else:
                error = "; ".join(f"{p['check']}: {p['detail']}" for p in guard["problems"])

        if error is None:
            query.is_valid, query.error = True, ""
            state["error_message"] = None
            state["attempts"] = 0
            return state

        self.logger.error(f"Query refused or failed: {error}")
        query.is_valid, query.error = False, error
        state["attempts"] = attempts + 1
        if state["attempts"] >= max_attempts:
            self.logger.error(f"Giving up after {state['attempts']} attempts; last error: {error}")
            state["error_message"] = self.MAX_ATTEMPTS_ERROR
        return state

    def _count_behind_limit(self, state: SQLState, guard: dict, query: Query) -> None:
        """When the guard's own LIMIT cut a model-written list, count every matching row so the answer gives
        the real total. Asked for all tasks of a milestone with 162, the answer said "there are 50"."""
        rows = query.result if isinstance(query.result, list) else []
        if not guard.get("added_limit") or len(rows) < MAX_ROWS:
            return
        try:
            counted = self.database._execute(f"SELECT COUNT(*) AS n FROM (\n{guard['scoped_sql']}\n) AS all_rows")
            total = int(list(dict(counted[0]).values())[0])
        except Exception as e:  # the list is still right as far as it goes; the answer says it may be cut
            self.logger.warning(f"Could not count the rows behind the limit: {type(e).__name__}: {e}")
            state["tool_note"] = (f"The list stops at {len(rows)} rows, the most that are read at once; more may "
                                  "match. Say that the list may not be complete.")
            return
        if total > len(rows):
            state["tool_total"] = total
            state["tool_note"] = (f"{total} rows match in all; only the first {len(rows)} are listed here. State "
                                  f"the total ({total}) and say that the first {len(rows)} are shown.")

    def _value_hints(self, state: SQLState, query: Query) -> list:
        """Closest real values for names in a 0-row query; once per question, and never on the last try."""
        if state.get("values_checked") or state.get("attempts", 0) + 1 >= state.get("max_attempts",
                                                                                 self.MAX_ATTEMPTS_DEFAULT):
            return []
        state["values_checked"] = True
        project_id = state["project_id"]
        return suggest(named_values(query.statement), lambda table, column: self._distinct_values(table, column,
                                                                                                project_id))

    def _distinct_values(self, table: str, column: str, project_id: int) -> list:
        # Identifiers come from fixed lists, never from the model's text; the project id is bound.
        if column not in TEXT_COLUMNS or table not in self.tables:
            return []
        sql = USER_VALUES_SQL.format(column=column) if table == "planz_users" else \
            TABLE_VALUES_SQL.format(column=column, table=table)
        rows = self.database._execute(sql, parameters={"project_id": project_id})
        return [row[column] for row in rows]

    def _tables_in(self, sql: str) -> list:
        try:
            names = {t.name for t in sqlglot.parse_one(sql, read="mysql").find_all(sqlglot.exp.Table)}
        except Exception:
            return []
        return [t for t in self.tables if t in names]

    def _tables_info(self, tables: list, project_id) -> str:
        """CREATE TABLE text and three sample rows per table, as the model may see them: only the columns a
        query can read, and sample rows of this project. SQLDatabase.get_table_info takes the first three
        rows of each table whoever they belong to, which put other projects' rows into the prompt."""
        parts = []
        for table in sorted(tables):
            create = self.database.get_table_info([table]).split("\n\n/*")[0].rstrip()
            shown = visible_columns(table, self.columns)
            if shown is not None:
                # drop the lines of the columns a query cannot read ("\tpassword VARCHAR(255), ")
                lines = [line for line in create.split("\n")
                         if not (m := re.match(r"\s+[`\"]?(\w+)[`\"]?\s", line)) or line.lstrip().startswith(
                             ("PRIMARY", "CONSTRAINT", "FOREIGN", "UNIQUE", "KEY", "CHECK"))
                         or m.group(1).lower() in shown]
                create = "\n".join(lines)
            try:
                rows = [dict(r) for r in self.database._execute(
                    view_sql(table, project_id=project_id, rules=self.scope, columns=self.columns) + " LIMIT 3")]
                header = "\t".join(rows[0]) if rows else ""
                body = "\n".join("\t".join(str(v)[:100] for v in row.values()) for row in rows)
                sample = f"\n\n/*\n{len(rows)} rows from {table} table:\n{header}\n{body}\n*/"
            except Exception as e:  # the schema alone is still useful to fix a query
                self.logger.warning(f"Sample rows of {table} not read, schema shown without them: "
                                    f"{type(e).__name__}: {e}")
                sample = ""
            parts.append(create + sample)
        return "\n\n".join(parts)

    def select_relevant_schemas(self, state: SQLState) -> SQLState:
        """Schema of the tables the fix needs: the model's pick, else the failed query's, else all."""
        query = state["current_query"]
        self.logger.info(f"4_1. Retrying after: {query.error}")
        prompt = ChatPromptTemplate.from_messages([
            SystemMessagePromptTemplate.from_template(RELEVANT_TABLES_PROMPT),
            HumanMessagePromptTemplate.from_template("Question: {question}")
        ])
        try:
            picked = dict((prompt | self.schema_llm.with_structured_output(SchemaRelevance)).invoke(
                {"question": state["current_question"], "table_names": ", ".join(self.tables)}))
            relevant = [t for t in picked.get("relevant_tables") or [] if t in self.tables]
        except Exception as e:
            self.logger.error(f"Table selection failed, falling back: {e}")
            relevant = []
        if not relevant:
            relevant = self._tables_in(query.statement) or list(self.tables)
            self.logger.info(f"No usable table pick; using {relevant}")
        try:
            state["tables_info"] = self._tables_info(relevant, state["project_id"])
        except Exception as e:
            self.logger.error(f"Could not read the schema of {relevant}: {e}")
            state["tables_info"] = None
        return state

    def generate_answer(self, state: SQLState) -> SQLState:
        if error_message := state.get("error_message"):
            state["answer"] = error_message
            return state

        if state["question_type"] == QuestionType.NON_PROJECT:
            if state["requires_clarification"]:
                state["answer"] = state["suggested_clarification"]
                state["requires_clarification"] = False
            return state

        query = state["current_query"]
        rows, note = cut_rows(query.result)
        details = {"query": query.statement, "reasoning": query.reasoning, "result": rows}
        try:
            facts = checks.computed_facts(query.result if isinstance(query.result, list) else [])
        except Exception as e:  # the answer still has the rows; only the precomputed sums are lost
            self.logger.error(f"computed_facts failed: {type(e).__name__}: {e}")
            facts = {}
        if state.get("tool_total"):
            # The builder's row cap cut the list: sums over the listed rows would pass for the whole, so only
            # the totals counted over every matching row are given.
            facts = {"rows": state["tool_total"], "rows_listed": len(rows), **(state.get("tool_sums") or {})}
        if state.get("tool_facts"):
            # two specs: sums over the mixed rows would mean nothing, the figures of each side do
            facts = state["tool_facts"]
            details["computed_by_code"] = facts
        elif facts.get("rows", 0) > 1:
            details["computed_by_code"] = facts  # copy these numbers; do not add rows up again
        if state.get("tool_matched"):
            details["matched"] = state["tool_matched"]  # e.g. 'Lan' was read as 'Lan Anh Nguyen'
        notes = [n for n in (state.get("tool_note"), note) if n]
        if notes:
            details["note"] = " ".join(notes)
        prompt = PromptTemplate(template=ANSWER_FILTER_PROMPT, input_variables=["query_details", "question", "language"])
        with traced("chat", "answer", {"question": state["current_question"], "rows": len(rows)},
                    subject_id=state.get("conversation_id"), model=model_name(self.answer_llm),
                    prompt=ANSWER_FILTER_PROMPT) as span:
            state["answer"] = self.answer_llm.invoke(
                prompt.format(question=state["current_question"], query_details=details,
                              language=answer_language(state.get("language")))).content
            span.output = state["answer"]
        self.logger.info("5. Answer generated")
        return state

    def execute_workflow(self, conversation_id: str, question: str, project_id: str, user_id: int,
                         workspace_link: str) -> str:
        return self.answer_with_details(conversation_id, question, project_id, user_id, workspace_link)["answer"]

    def answer_with_details(self, conversation_id: str, question: str, project_id, user_id: int,
                            workspace_link: str, choice: dict | None = None, draws_options: bool = False) -> dict:
        """The answer plus the final SQL, its rows and the question type (used by the gold-set eval).
        Every chat answer leaves through here, whichever path wrote it, so this is where its HTML is cut
        down to what may reach a browser (html_safe): stored text and the model are not trusted with markup.

        choice: {"id", "key"} when the user picked one of the options the turn before offered (choices.py);
        raises choices.Expired when those options are no longer open. draws_options: the client shows the
        options as buttons, so the answer text does not repeat them as a list.
        out["options"] is what the client may show, or None."""
        out = self._answer_turn(conversation_id, question, project_id, user_id, workspace_link, choice,
                                draws_options)
        out = {**out, "options": choices.public(out.get("options")), "picked": out.get("picked")}
        cleaned, removed = html_safe.clean(out.get("answer"))
        if not removed:
            return {**out, "answer": cleaned}
        self.logger.warning(f"Chat {conversation_id}: markup removed from the answer before it is sent: {removed}")
        return {**out, "answer": cleaned, "markup_removed": removed}

    def _answer_turn(self, conversation_id: str, question: str, project_id, user_id, workspace_link: str,
                     choice: dict | None, draws_options: bool) -> dict:
        """A pick of the options the turn before left open is answered by code; everything else is a normal
        message. A typed number or the exact label of an option counts as picking it."""
        picked = None
        if choices.enabled():
            pending = self.memory.open_options(conversation_id)
            if choice:
                picked = choices.find(pending, choice.get("id"), choice.get("key"))
            else:
                picked = choices.typed(pending, question)
        elif choice:
            raise choices.Expired("options are turned off on this server")
        if picked is not None:
            out = self._answer_choice(conversation_id, question, picked, project_id, user_id, workspace_link,
                                      draws_options)
            # Told to the client, so it marks the right button when the user typed "2" instead of clicking.
            return {**out, "picked": {"id": pending["id"], "key": picked["key"]}}
        return self._answer_details(conversation_id, question, project_id, user_id, workspace_link, draws_options)

    def _answer_choice(self, conversation_id: str, question: str, picked: dict, project_id, user_id,
                       workspace_link: str, draws_options: bool) -> dict:
        """The answer for an option the user picked. What the option means was fixed when it was offered
        (a query spec with the name settled, or one item's id), so nothing is read by the model here except
        the rows it writes the answer from. When that fails for any reason the label is answered as a typed
        reply, which is what the user would have done without buttons."""
        apply = picked.get("apply") or {}
        said = (question or "").strip() or picked["label"]

        def as_typed(why: str | None = None) -> dict:
            if why:
                self.logger.warning(f"Choice {picked.get('key')} of {conversation_id} could not be applied "
                                    f"({why}); its label is answered as a typed reply")
            # A name alone says nothing about the language ("Minh Vo Nhat" after an English question), so
            # the reply keeps the language of the turn that offered the options.
            return self._answer_details(conversation_id, apply.get("text") or picked["label"], project_id,
                                        user_id, workspace_link, draws_options,
                                        lang=self.memory.last_state(conversation_id).get("lang"))

        if apply.get("kind") not in ("spec", "item"):
            return as_typed(None if apply.get("kind") == "say" else f"unknown kind {apply.get('kind')!r}")
        try:
            project = parse_project_id(project_id)
        except ValueError as e:
            self.logger.error(f"Refused chat {conversation_id}: {e}")
            return {"answer": self.INVALID_PROJECT_ERROR, "query": None, "rows": [], "question_type": None,
                    "tool": None}
        last = self.memory.last_state(conversation_id)
        lang = last.get("lang") or detect_language(said)
        uid = int(user_id) if str(user_id or "").strip().isdigit() else None
        asked = apply.get("question") or last.get("question") or said
        trace = {"path": "choice", "choice": {"kind": apply["kind"], "key": picked.get("key")}}
        out = {"answer": "", "query": None, "rows": [], "question_type": None, "tool": None, "trace": trace}
        saved = {"lang": lang, "asked_self": False, "question": asked}
        try:
            values = query_builder.project_values(self.database, project)
            if apply["kind"] == "spec":
                spec = query_builder.QuerySpec(**apply["spec"])
                result = self._run_spec(spec, values, project, uid, workspace_link)
                again = (choices.for_open_name(spec, result.get("open"), asked, lang)
                         if (result.get("open") or {}).get("how") == "several" else None)
                if again is not None:
                    # Another name of the same spec is open too: one more question, with this pick kept.
                    out.update(answer=choices.as_html(again, with_list=not draws_options), options=again,
                               question_type=SUBJECT_TYPE[spec.subject].value, tool=f"builder:{spec.subject}")
                    saved.update(action="query", spec=apply["spec"], shown=[], options=again)
                elif result["note"] is not None:
                    return as_typed(f"spec: {result['note'][:120]}")
                else:
                    state = self._new_state(conversation_id, said, project, user_id, workspace_link, lang)
                    state["milestone_dates"] = values.get("milestone_dates") or {}
                    state = self._write_from_result(state, asked, spec, result)
                    out.update(answer=state["answer"], question_type=state["question_type"].value,
                               tool=state["tool"], query=result["sql"], rows=result["rows"])
                    saved.update(action="query", spec=apply["spec"], shown=chat_action.shown_items(result["rows"]))
                trace["spec"] = apply["spec"]
            else:
                ref = apply.get("item") or {}
                user = values["people"].get(uid) or "a team member not on any task"
                looked = self._read_item(SimpleNamespace(find="", question=asked), asked, None, values, project,
                                         user, last, workspace_link, lang, conversation_id,
                                         items=[SimpleNamespace(kind=ref.get("kind"), id=ref.get("id"))])
                if looked.get("answer") is None:
                    return as_typed(f"item: {looked.get('problem')}")
                out.update(answer=looked["answer_plain"], rows=looked["rows"],
                           question_type=looked["question_type"].value, tool="lookup")
                saved.update(action="lookup", spec=None, shown=looked["used"] or [picked["label"]])
        except Exception as e:
            self.logger.exception(f"Choice of {conversation_id} failed: {e}")
            return as_typed(f"{type(e).__name__}")
        try:
            self.memory.add_interaction(conversation_id, said, out["answer"], query=out["query"],
                                        question_type=out["question_type"], state=saved)
        except Exception as e:  # losing one turn of history must not lose the answer
            self.logger.error(f"Could not save chat turn for {conversation_id}: {e}")
        return out

    def _answer_details(self, conversation_id: str, question: str, project_id, user_id: int,
                        workspace_link: str, draws_options: bool = False, lang: str | None = None) -> dict:
        out = {"answer": "", "query": None, "rows": [], "question_type": None, "tool": None}
        try:
            project = parse_project_id(project_id)
        except ValueError as e:
            self.logger.error(f"Refused chat {conversation_id}: {e}")
            return {**out, "answer": self.INVALID_PROJECT_ERROR}
        if chat_flow() == "action":
            return self._answer_action(conversation_id, question, project, user_id, workspace_link, draws_options,
                                       lang)
        return self._answer_legacy(conversation_id, question, project, user_id, workspace_link,
                                   lang or detect_language(question))

    def _answer_legacy(self, conversation_id: str, question: str, project: int, user_id, workspace_link: str,
                       lang) -> dict:
        """Rewrite the follow-up, classify, pick a query (builder or fixed), text-to-SQL if needed, answer."""
        out = {"answer": "", "query": None, "rows": [], "question_type": None, "tool": None}
        state = {
            "conversation_id": conversation_id,
            "current_question": question,
            "original_question": question,
            "project_id": project,
            "user_id": user_id,
            "workspace_link": workspace_link,
            "max_attempts": self.MAX_ATTEMPTS_DEFAULT,
            "attempts": 0,
            "current_query": None,
            "error_message": None,
            "values_checked": False,
            "tool": None,
            "context_window": self.CONTEXT_WINDOW,
            "history_context": self.memory.get_formatted_history(conversation_id, limit=self.CONTEXT_WINDOW),
            "language": lang,
        }
        try:
            response = self.sql_workflow.invoke(state)
        except Exception as e:
            self.logger.exception(f"Chat {conversation_id} failed: {e}")
            return {**out, "answer": self.FAILED_ERROR}

        query = response.get("current_query")
        question_type = getattr(response.get("question_type"), "value", response.get("question_type"))
        out.update(answer=response.get("answer") or "", question_type=question_type, tool=response.get("tool"),
                   query=query.statement if query else None,
                   rows=query.result if query and query.is_valid and isinstance(query.result, list) else [])
        try:
            self.memory.add_interaction(conversation_id, question, out["answer"], query=out["query"],
                                        question_type=question_type)
        except Exception as e:  # losing one turn of history must not lose the answer
            self.logger.error(f"Could not save chat turn for {conversation_id}: {e}")
        return out

    # ---------- action flow ----------

    def _act(self, system: str, human: str, conversation_id: str, extra: str | None = None):
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_core.prompt_values import ChatPromptValue
        messages = [SystemMessage(content=system), HumanMessage(content=human)]
        if extra:
            messages.append(HumanMessage(content=extra))
        with traced("chat", "act" if not extra else "act_revise", {"message": human[-500:], "observation": extra},
                    subject_id=conversation_id, model=model_name(self.act_llm or self.tool_llm),
                    prompt=chat_action.ACTION_PROMPT) as span:
            action = None
            if self.act_llm is not None:
                try:
                    action = self.act_llm.with_structured_output(chat_action.ChatAction, method="json_schema").invoke(
                        ChatPromptValue(messages=messages))
                except Exception as e:  # the same step without reasoning still decides
                    self.logger.warning(f"Action step with reasoning failed for {conversation_id}, asking "
                                        f"without it: {type(e).__name__}: {e}")
            if action is None:
                action = self.tool_llm.with_structured_output(chat_action.ChatAction).invoke(
                    ChatPromptValue(messages=messages))
            span.output = action.model_dump()
        return action

    def _turn_inputs(self, conversation_id: str, question: str, project: int, uid, lang, last: dict) -> dict:
        """What the action step reads for one turn: the event's values, the prompt, the history and what
        grounding found. Shared by the chat flow and first_action(), so a stage eval reads the same inputs."""
        values = query_builder.project_values(self.database, project)
        system = (chat_action.ACTION_PROMPT.format(language=answer_language(lang))
                  + capabilities.to_prompt() + "\n\n"
                  + query_builder.prompt_text(values, query_builder.today_of(self.database), one_item=False,
                                              titles=0))
        history = self.memory.get_formatted_history(conversation_id, limit=3, max_answer_chars=200)
        # This label was once read as the question ("???" got "which member has no task?" back). Rewording
        # it moved the first action on 4 of 78 first messages, two of them for the worse, so the wording
        # stays and checks.decision_findings() handles small talk in code instead.
        user = values["people"].get(uid, "a team member not on any task") if uid is not None else "unknown"
        context = " ".join([str(last.get("question") or "")] + [str(x) for x in (last.get("shown") or [])])
        grounded = self._ground(question, project, uid, context)
        text = grounded.to_prompt() if grounded else ""
        return {"values": values, "system": system, "history": history, "grounded": grounded,
                "grounding_text": text, "human": chat_action.state_text(history, last, user, question, text)}

    def first_action(self, conversation_id: str, question: str, project_id, user_id) -> dict:
        """The action step alone: what the model decides first, before any check, query or answer.

        For tests/realistic/stage_eval.py, which scores this stage against labelled messages. Nothing is
        saved to the conversation. Returns {action: ChatAction, grounding: str, asker: str | None}."""
        project = parse_project_id(project_id)
        last = self.memory.last_state(conversation_id)
        lang = detect_language(question) or last.get("lang")
        uid = int(user_id) if str(user_id or "").strip().isdigit() else None
        turn = self._turn_inputs(conversation_id, question, project, uid, lang, last)
        action = self._act(turn["system"], turn["human"], conversation_id)
        return {"action": action, "grounding": turn["grounding_text"], "asker": turn["values"]["people"].get(uid),
                "system": turn["system"], "human": turn["human"],
                "previous_asked_self": bool(last.get("asked_self"))}

    def _whose_rows(self, question: str, conversation_id: str, asker, asked: dict) -> str | None:
        """The small question behind a "me" filter (chat_action.WHOSE_PROMPT): "own", "continues_previous" or
        "not_own"; None when the call failed. It reads the user's previous message as typed, not the
        stand-alone rewording, which often names the asker where the user asked a favour.
        asked: the turn's memo, so a revised spec or the SQL guard does not ask a second time."""
        if "scope" in asked:
            return asked["scope"]
        asked["scope"], asked["part"] = None, None
        try:
            turns = self.memory.get_conversation_history(conversation_id, 1)
            previous = (turns[-1].get("user_message") if turns else "") or "(none)"
            text = chat_action.WHOSE_PROMPT.format(user=asker or "a team member", previous=previous,
                                                   message=question)
            with traced("chat", "whose_rows", {"message": question[-500:], "previous": previous[-200:]},
                        subject_id=conversation_id, model=model_name(self.tool_llm),
                        prompt=chat_action.WHOSE_PROMPT) as span:
                from langchain_core.messages import HumanMessage
                from langchain_core.prompt_values import ChatPromptValue
                # A JSON-schema answer, as the question was measured (a local server keeps its own method).
                whose = self.tool_llm.with_structured_output(chat_action.WhoseRows, method="json_schema").invoke(
                    ChatPromptValue(messages=[HumanMessage(content=text)]))
                span.output = whose.model_dump()
            asked["scope"], asked["part"] = whose.scope, whose.part or "any"
        except Exception as e:
            self.logger.error(f"'Whose rows' question failed for {conversation_id}, the model's filter stands: "
                              f"{type(e).__name__}: {e}")
        return asked["scope"]

    def _settle_self(self, action, question: str, previous_asked_self: bool, asker, conversation_id: str,
                     asked: dict | None = None):
        """A "me" filter in the spec is settled by one small question of its own (_whose_rows), asked only
        when the spec has such a filter. Kept when the message asks for the asker's own rows or continues a
        turn that did; removed otherwise. A failed call keeps the model's filter and says so in the log.

        The same answer says which part the asker plays (any / assignee / collaborator / not_assignee), and
        that replaces the spec's person_part. A task spec with no person, from a message with a first-person
        word, is asked about too: when the answer is "own" the filter is added.

        Returns (action, how): how is "" (no such filter), "own", "continued", "unchecked", "dropped" or
        "added"."""
        asked = {} if asked is None else asked
        if action.spec is None:
            return action, ""
        if not chat_action.is_self(action.spec.person, asker):
            if asker and chat_action.may_miss_self(action.spec, question) \
                    and self._whose_rows(question, conversation_id, asker, asked) == "own":
                self.logger.info(f"Added the 'me' filter the spec left out: {question!r}")
                action.spec = action.spec.model_copy(update={"person": "me", "person_part": asked.get("part") or "any"})
                return action, "added"
            return action, ""
        how = chat_action.keeps_self(self._whose_rows(question, conversation_id, asker, asked), previous_asked_self)
        if how == "dropped" and action.spec.also_person.strip():
            # "Khoa and I": the asker is one of two people the message names. Without them the list would be
            # the other person's alone and still be presented as the tasks of both.
            how = "own"
        if how == "dropped":
            self.logger.info(f"Dropped a 'me' filter the message does not ask for: {question!r}")
            action.spec = chat_action.without_self(action.spec)
        elif how == "own" and asked.get("part") and asked["part"] != action.spec.person_part:
            action.spec = action.spec.model_copy(update={"person_part": asked["part"]})
        return action, how

    def _drop_impossible_period(self, action, trace: dict) -> None:
        """A deadline window after today on overdue or late tasks finds nothing: the window goes."""
        if action.action != "query":
            return
        fixed = chat_action.impossible_period(action.spec, query_builder.today_of(self.database).isoformat())
        if fixed is not None:
            self.logger.info(f"Dropped a period after today from a {fixed.status} spec: "
                             f"{action.spec.date_from}..{action.spec.date_to}")
            trace["period_dropped"] = [action.spec.date_from, action.spec.date_to]
            action.spec = fixed

    @staticmethod
    def _filters_label(filters: dict, lang) -> str:
        """Carried filters in a few words: the part (overview.scope_label), then priority and title words."""
        vi = lang == "vi"
        parts = [overview.scope_label(filters, lang)]
        if filters.get("priority"):
            word = {"high": ("cao", "high"), "medium": ("trung b\u00ecnh", "medium"), "low": ("th\u1ea5p", "low")}
            vi_word, en_word = word.get(filters["priority"], (filters["priority"], filters["priority"]))
            parts.append(f"\u01b0u ti\u00ean {vi_word}" if vi else f"{en_word} priority")
        if filters.get("text"):
            parts.append(f"t\u00ean c\u00f3 \u201c{filters['text']}\u201d" if vi else f"titles with \u201c{filters['text']}\u201d")
        return ", ".join(p for p in parts if p)

    def _new_state(self, conversation_id: str, question: str, project: int, user_id, workspace_link: str,
                   lang) -> dict:
        return {"conversation_id": conversation_id, "original_question": question, "current_question": question,
                "project_id": project, "user_id": user_id, "workspace_link": workspace_link,
                "max_attempts": self.MAX_ATTEMPTS_DEFAULT, "attempts": 0, "current_query": None,
                "error_message": None, "values_checked": False, "tool": None, "tool_note": None,
                "tool_matched": None, "requires_clarification": False, "suggested_clarification": "",
                "language": lang, "context_window": self.CONTEXT_WINDOW, "history_context": ""}

    def _write_from_result(self, state: dict, question: str, spec, result: dict, facts: dict | None = None) -> dict:
        """The answer written from rows the query builder returned (a normal turn, or a picked option)."""
        state.update(current_question=question, question_type=SUBJECT_TYPE[spec.subject], tool_facts=facts,
                     tool=f"builder:{spec.subject}",
                     tool_note=" ".join(n for n in (result["note"] or self._cap_note(result),
                                                    chat_action.split_note(result.get("split"))) if n) or None,
                     tool_matched=result["matched"], tool_total=result.get("total"),
                     tool_sums=({"amount_of_all_rows": float(result["total_amount"])}
                                if result.get("total_amount") is not None else None),
                     current_query=Query(statement=result["sql"] or "", is_valid=True, result=result["rows"],
                                         reasoning=f"Query builder: {spec.model_dump(exclude_defaults=True)}"))
        return self.generate_answer(state)

    def _answer_action(self, conversation_id: str, question: str, project: int, user_id, workspace_link: str,
                       draws_options: bool = False, lang: str | None = None) -> dict:
        """One decision step, at most one revision after looking at the result, then the answer.

        out["trace"] says what each stage did, so an eval can score the decision, the spec and the answer
        apart: first and final action, the spec run, whether the observation forced a revision, the path that
        made the answer (builder / sql / reply / clarify / legacy) and the grounding lines the model saw."""
        trace = {"action": None, "final_action": None, "spec": None, "observation": None, "revised": False,
                 "relaxed": False, "path": None, "grounding": "", "decision_note": None, "assumed": None}
        out = {"answer": "", "query": None, "rows": [], "question_type": None, "tool": None, "trace": trace}
        last = self.memory.last_state(conversation_id)
        # lang is given for a picked option: its text is a name, which has no language of its own
        lang = lang or detect_language(question) or last.get("lang")
        uid = int(user_id) if str(user_id or "").strip().isdigit() else None
        state = self._new_state(conversation_id, question, project, user_id, workspace_link, lang)
        # asked_self: this turn is about the asker's own rows (the small "whose rows" question said so, or the
        # turn continues one that was). The next turn may inherit it.
        saved = {"lang": lang, "asked_self": False}
        whose = {}   # the small question's answer, asked once per turn at most
        try:
            turn = self._turn_inputs(conversation_id, question, project, uid, lang, last)
            values, system, human = turn["values"], turn["system"], turn["human"]
            history, grounded = turn["history"], turn["grounded"]
            state["milestone_dates"] = values.get("milestone_dates") or {}
            trace["grounding"] = turn["grounding_text"]
            if grounding.vague(question, grounded) and last.get("action") in (None, "reply"):
                # "sao r a", "any news?" as a first message: answered as if clear, it got a guess right 1 time
                # in 10. Code asks which part of the event, with what the data shows for each, and no model call.
                topics = self._ask_topic(project, values["people"].get(uid), lang)
                if topics is not None:
                    trace.update(action="clarify", final_action="clarify", path="vague")
                    out.update(answer=choices.as_html(topics, with_list=not draws_options),
                               question_type=QuestionType.NON_PROJECT.value,
                               options=topics if choices.enabled() else None)
                    saved.update(action="clarify", spec=None, shown=[])
                    return self._save_turn(conversation_id, question, out, saved, trace)
            try:
                action = self._act(system, human, conversation_id)
                trace["action"] = action.action
            except Exception as e:
                # A timeout or a broken structured answer from the action step: the older flow (rewrite,
                # classify, pick) still answers, so the user never gets an error for this alone.
                self.logger.error(f"Action step failed for {conversation_id}, using the legacy flow: "
                                  f"{type(e).__name__}: {e}")
                trace["path"] = "legacy"
                return {**self._answer_legacy(conversation_id, question, project, user_id, workspace_link, lang),
                        "trace": trace}
            # The choice of action, checked by code once (small talk asked back, a question back the earlier
            # turn already settles). The model decides again with the finding in view.
            assumed = ""
            doubt = checks.decision_findings(action.action, question, grounded, last)
            if doubt:
                trace["decision_note"] = doubt
                try:
                    action = self._act(system, human, conversation_id, f"Observation: {doubt}")
                    self.logger.info(f"Action decided again ({trace['action']} -> {action.action}): {doubt[:80]}")
                    if trace["action"] == "clarify" and action.action in ("query", "sql", "lookup", "overview"):
                        # A question back turned into an answer for one reading: the user is shown that reading.
                        assumed = checks.assumption_line(lang, action.question)
                except Exception as e:
                    self.logger.error(f"Second decision failed for {conversation_id}, keeping the first: "
                                      f"{type(e).__name__}: {e}")
                if action.action != "reply" and grounding.no_content(question) and last.get("action") != "clarify":
                    # Asked twice and still treating "???" or "da vang" as a data question: code answers.
                    self.logger.warning(f"Small talk still not a reply after the finding; fixed line used: {question!r}")
                    action.action, action.spec, action.reply = "reply", None, checks.small_talk_reply(lang)
                    trace["decision_forced"] = True
            if chat_action.needs_sql(action):
                # The spec says what it cannot express: text-to-SQL, whatever action carried the spec. Left to
                # the label alone, the same message went to the builder in one run and to SQL in the next.
                self.logger.info(f"Spec marked unsupported ({action.spec.unsupported!r}); text-to-SQL: {question!r}")
                trace["routed"], action.action = f"{action.action} -> sql", "sql"
            result = looked = None
            if action.action == "lookup":
                user = values["people"].get(uid) or "a team member not on any task"
                looked = self._read_item(action, question, grounded, values, project, user, last,
                                         workspace_link, lang, conversation_id)
                trace["lookup"] = {k: looked[k] for k in ("find", "candidates", "used", "found", "others", "problem")
                                   if k in looked}
                if looked.get("answer") is None:
                    # Nothing found to read, or the reading step failed: text-to-SQL answers the stand-alone
                    # question, as for any request the other paths cannot place.
                    self.logger.warning(f"Lookup gave no answer ({looked.get('problem')}); using text-to-SQL: "
                                        f"{question!r}")
                    looked = None
            summary = None
            if action.action == "overview":
                user = values["people"].get(uid) or "a team member not on any task"
                part = None
                scope = chat_action.overview_scope(action.spec, query_builder.today_of(self.database).isoformat())
                if scope is not None:
                    # Advice about a part of the event: the builder lists that part's open tasks, the same
                    # figures are computed from them. A part it cannot place falls back to the whole event.
                    action.spec = scope
                    action, mine = self._settle_self(action, question, bool(last.get("asked_self")),
                                                     values["people"].get(uid), conversation_id, whose)
                    trace["self"] = mine or None
                    listed = self._run_spec(action.spec, values, project, uid, workspace_link)
                    if listed.get("note") is None and listed.get("sql"):
                        part = {"rows": listed["rows"], "total": listed.get("total"),
                                "scope": {**(listed.get("matched") or {}),
                                          **{k: v for k, v in action.spec.model_dump(exclude_defaults=True).items()
                                             if k in ("date_from", "date_to", "status", "person_part", "text")}}}
                        if action.spec.status == "open":
                            # Done of all the part's tasks: the list above holds only the open ones.
                            counted = self._run_spec(action.spec.model_copy(update={
                                "status": "any", "measure": "count", "group_by": "status"}),
                                values, project, uid, workspace_link)
                            if counted.get("note") is None:
                                part["counts"] = counted["rows"]
                            else:
                                self.logger.warning(f"Part overview without done of all: {counted.get('note')}")
                    else:
                        self.logger.warning(f"Overview scope could not be listed ({listed.get('note')}); "
                                            f"the whole event is used: {question!r}")
                summary = self._overview_answer(action, question, project, user, lang, conversation_id, part)
                if (part is None and not assumed and not chat_action.asks_whole(question)
                        and not (grounded is not None and grounded.names_a_part())):
                    # "e oi tinh hinh", "moi thu on ca chu": the whole event is the reading taken, said first.
                    assumed = checks.assumption_line(lang, "t\u00ecnh h\u00ecnh chung c\u1ee7a c\u1ea3 s\u1ef1 ki\u1ec7n"
                                                     if lang == "vi" else "how the whole event is going")
                if part is not None:
                    trace["overview_scope"] = part["scope"]
                trace["overview"] = {k: summary[k] for k in ("points", "errors", "problem", "verdict") if k in summary}
                if summary.get("answer") is None:
                    # No figures at all: text-to-SQL answers the stand-alone question instead.
                    self.logger.warning(f"Overview gave no answer ({summary.get('problem')}); using text-to-SQL: "
                                        f"{question!r}")
                    summary, action.action = None, "sql"
            if action.action == "query" and action.spec is not None:
                # The spec as the model wrote it, before code edits it: tells a model slip from a code slip.
                trace["spec_model"] = action.spec.model_dump(exclude_defaults=True)
                action, mine = self._settle_self(action, question, bool(last.get("asked_self")),
                                                 values["people"].get(uid), conversation_id, whose)
                trace["self"] = mine or None
                if mine == "dropped":
                    trace["self_dropped"] = True
                short = chat_action.narrow_to_said_name(action.spec, question, values["people"],
                                                        (last.get("spec") or {}).get("person"),
                                                        action.person_because, history)
                if short is not None:
                    self.logger.info(f"Person cut back to the name the user said ({short.person!r}): {question!r}")
                    action.spec = short
                self._drop_impossible_period(action, trace)
                result = self._run_spec(action.spec, values, project, uid, workspace_link)
                problem = chat_action.observation(action.spec, result)
                loose = chat_action.title_only(action.spec) if problem else None
                if loose is not None:
                    # The model often adds person/status/dates nobody asked for; a named task wins over them.
                    retry = self._run_spec(loose, values, project, uid, workspace_link)
                    if retry["rows"]:
                        self.logger.info(f"Empty spec relaxed to title only: {loose.text!r}")
                        action.spec, result, problem = loose, retry, None
                        trace["relaxed"] = True
                # Up to two revisions: an empty or failed result, or a spec that leaves out a date, an amount or
                # an item the message names (checks.py). A revision that returns the same spec ends the loop.
                for _ in range(self.MAX_REVISIONS):
                    if not problem:
                        problem = " ".join(checks.ignored_findings(action.spec)
                                           + checks.spec_findings(action.spec, result, grounded, question)) or None
                    if not problem:
                        break
                    trace["observation"], trace["revised"] = problem, True
                    before = action.spec.model_dump(exclude_defaults=True)
                    extra = (f"Observation: {problem}\nYour spec was {action.spec.model_dump_json(exclude_defaults=True)}."
                             " If the spec misread the message, return a corrected action. If the result is truly"
                             " the answer (e.g. nothing is overdue), return the same spec.")
                    try:
                        revised = self._act(system, human, conversation_id, extra)
                    except Exception as e:
                        # A failed revision must not lose the turn: the first spec and its result stand.
                        self.logger.error(f"Revision step failed for {conversation_id}, keeping the first "
                                          f"spec: {type(e).__name__}: {e}")
                        trace["revision_error"] = f"{type(e).__name__}: {e}"[:200]
                        break
                    self.logger.info(f"Action revised after observation ({problem}): {revised.action}")
                    action = revised
                    if action.action == "query":
                        # A revision often writes the "me" filter back; the turn's memo answers, no new call.
                        action, _ = self._settle_self(action, question, bool(last.get("asked_self")),
                                                      values["people"].get(uid), conversation_id, whose)
                        self._drop_impossible_period(action, trace)
                    result = (self._run_spec(action.spec, values, project, uid, workspace_link)
                              if action.action == "query" and action.spec is not None else None)
                    if result is None or action.spec.model_dump(exclude_defaults=True) == before:
                        break
                    problem = chat_action.observation(action.spec, result)
            if action.action == "query" and action.spec is not None and result is not None:
                both = self._answer_each_namesake(action.spec, result, grounded, values, project, uid,
                                                  workspace_link, lang)
                if both is not None:
                    action.spec, result, said = both
                    assumed = said or assumed
                    trace["namesakes"] = "one" if said else ("each" if result["rows"] else "ask")
            scope_alt = scope_line = None
            if (action.action == "query" and action.spec is not None and action.spec2 is None and not assumed
                    and chat_action.is_empty(action.spec, result)):
                carried = chat_action.carried_filters(action.spec, last.get("spec"))
                if carried:
                    # Nothing found with filters the previous turn set and this message did not say again: the
                    # answer is the wider set, says the reading it took, and says the narrow one found none.
                    # Said as a fact, "no task of yours is overdue" (next week only) was wrong for 3 tasks.
                    wider = chat_action.without(action.spec, carried)
                    ran = self._run_spec(wider, values, project, uid, workspace_link)
                    if ran.get("note") is None and not chat_action.is_empty(wider, ran):
                        label = self._filters_label(carried, lang)
                        self.logger.info(f"Empty with carried filters {carried}; answered without them: {question!r}")
                        action.spec, result = wider, ran
                        action.question = question
                        not_only = (f"kh\u00f4ng ch\u1ec9 {label}" if lang == "vi" else f"not only {label}")
                        assumed = checks.assumption_line(lang, f"{question.strip().rstrip('?.! ')} ({not_only})")
                        scope_line = (f"N\u1ebfu ch\u1ec9 t\u00ednh {label} th\u00ec kh\u00f4ng c\u00f3 k\u1ebft qu\u1ea3 n\u00e0o."
                                      if lang == "vi" else f"Counting only {label}, there are none.")
                        trace["carried_dropped"] = carried
            follow_up = (last.get("action") in ("query", "sql", "overview") and grounded is not None
                         and not grounded.names_a_part() and bool(chat_action.part_of(last.get("spec"))))
            other = (chat_action.other_scope(action.spec, last.get("spec"))
                     if follow_up and not assumed and action.action == "query" and action.spec is not None
                     and result is not None and result["note"] is None else None)
            label = overview.scope_label(chat_action.part_of(last.get("spec")), lang) if other else ""
            if other is not None and action.spec2 is None:
                # "con bn tien" after a turn about one part: that part again, or the whole event (a date in the
                # message narrows the time, not the part). The likely reading is the part the conversation is
                # on, unless the message says the whole event; the answer says which reading it took and
                # offers the other one.
                reading = action.question or question
                if other[1] == "part" and not chat_action.asks_whole(question):
                    kept = self._run_spec(other[0], values, project, uid, workspace_link)
                    if kept.get("note") is None:
                        self.logger.info(f"Follow-up kept on the previous part ({label}): {question!r}")
                        other, action.spec, result = (action.spec, "whole"), other[0], kept
                        only = "ch\u1ec9 " if lang == "vi" else "only "
                        reading = f"{question.strip().rstrip('?.! ')} ({only}{label})"
                        trace["scope_kept"] = True
                ran = self._run_spec(other[0], values, project, uid, workspace_link)
                if ran.get("note") is None:
                    figure = query_builder.figure(other[0], ran) or {}
                    detail = (choices.rows_detail(lang, "tasks", figure["value"]) if figure.get("what") == "tasks"
                              else f"{figure['value']:,.0f}" if isinstance(figure.get("value"), (int, float)) else "")
                    scope_alt = choices.for_scope(other[0], other[1], label, question, lang, detail)
                    if scope_alt is not None:
                        assumed = checks.assumption_line(lang, reading)
                        trace["other_scope"] = other[1]
            elif other is not None:
                # Two figures set against each other ("money left" = plan minus spending): the reading is said
                # and the other scope named in the closing line; no option, which would need both specs.
                assumed = checks.assumption_line(lang, action.question or question)
                whole = "c\u1ea3 s\u1ef1 ki\u1ec7n" if lang == "vi" else "the whole event"
                only = f"ch\u1ec9 {label}" if lang == "vi" else f"only {label}"
                scope_line = checks.other_reading_line(lang, whole if other[1] == "whole" else only)
                trace["other_scope"] = other[1]
            elif follow_up and not assumed and action.action == "sql":
                assumed = checks.assumption_line(lang, action.question or question)
            saved["question"] = action.question
            # The spec that is saved for the next turn is settled too: a spec written for the sql action has
            # not been through the check yet (a query spec has, and the turn's memo answers without a call).
            if action.action in ("query", "sql"):
                action, mine = self._settle_self(action, question, bool(last.get("asked_self")),
                                                 values["people"].get(uid), conversation_id, whose)
                # "added" stays visible: the second look only sees the filter code put there
                trace["self"] = "added" if trace.get("self") == "added" and mine == "own" else (mine or trace.get("self"))
                saved["asked_self"] = mine in ("own", "continued", "unchecked", "added")
            trace["final_action"] = action.action
            trace["assumed"] = assumed or None
            trace["spec"] = action.spec.model_dump(exclude_defaults=True) if action.spec is not None else None
            two = None
            if action.spec2 is not None and action.spec is not None and action.spec2.model_dump(
                    exclude_defaults=True) == action.spec.model_dump(exclude_defaults=True):
                action.spec2 = None   # the same spec twice compares nothing; the single result answers
            if action.action == "query" and action.spec2 is not None and result is not None and result["note"] is None:
                # Two figures set against each other: code runs the second spec and does the arithmetic.
                # When either side has no single figure, text-to-SQL answers with both specs as context.
                second = action.spec2
                if trace.get("self") == "dropped" and chat_action.is_self(second.person, values["people"].get(uid)):
                    second = chat_action.without_self(second)
                other = self._run_spec(second, values, project, uid, workspace_link)
                a, b = query_builder.figure(action.spec, result), query_builder.figure(second, other)
                facts = query_builder.combine(a, b) if a and b else None
                trace["spec2"] = second.model_dump(exclude_defaults=True)
                if facts is None:
                    self.logger.warning(f"Two specs gave no pair of figures ({other.get('note')}; {a}; {b}); "
                                        f"using text-to-SQL: {question!r}")
                    trace["two"], result = "sql", None
                else:
                    trace["two"] = facts
                    two = {"facts": facts, "spec": second, "result": other}
            elif action.action != "query" or result is None:
                action.spec2 = None

            # A name the builder left open because several rows share it: the candidates are in the data,
            # so code asks, with one option per candidate (choices.py), and the model writes nothing.
            asked = None
            if (choices.enabled() and action.action == "query" and action.spec is not None and result is not None
                    and not result["rows"] and (result.get("open") or {}).get("how") == "several"):
                asked = choices.for_open_name(action.spec, result["open"], action.question or question, lang,
                                              choices.people_details(grounded))
            if action.action == "reply" and action.reply_kind in ("not_stored", "decline_write"):
                # The model only decides the kind; the sentence is fixed text (capabilities.py), the same on
                # every run and with nothing in it the data does not show.
                out.update(answer=capabilities.reply(action.reply_kind, lang, action.about or ""),
                           question_type=QuestionType.NON_PROJECT.value)
                saved.update(action="reply", spec=last.get("spec"), shown=last.get("shown"))
                trace["path"], trace["reply_kind"] = "reply", action.reply_kind
            elif action.action in ("reply", "clarify"):
                text = (action.reply or "").strip() or ("Bạn có thể nói rõ hơn được không?" if lang == "vi"
                                                         else "Could you say a bit more about what you need?")
                out.update(answer=f"<p>{html.escape(text)}</p>", question_type=QuestionType.NON_PROJECT.value)
                saved.update(action=action.action, spec=last.get("spec"), shown=last.get("shown"))
                trace["path"] = action.action
                if action.action == "clarify" and choices.enabled():
                    # The model asked back in its own words; a name several people share is offered as
                    # buttons beside it, so the reply is a full name and not another open word.
                    # Grounding misses a name at the start of a sentence, so the people the question
                    # itself names in full are offered too; both lists come from the event's data.
                    out["options"] = (choices.for_people(grounded, lang)
                                      or choices.for_named(text, getattr(getattr(grounded, "index", None),
                                                                         "people", None), lang))
            elif summary is not None:
                out.update(answer=self._with_reading(assumed, summary["answer"]), rows=summary["rows"],
                           question_type=QuestionType.GENERAL_REQUEST.value, tool="overview")
                # A part of the event keeps its spec, so "and next week?" continues from it.
                saved.update(action="overview", shown=summary["shown"] or last.get("shown"),
                             spec=(action.spec.model_dump(exclude_defaults=True)
                                   if trace.get("overview_scope") is not None and action.spec is not None else None))
                saved["asked_self"] = trace.get("self") in ("own", "continued", "unchecked", "added")
                trace["path"] = "overview"
            elif looked is not None:
                # Other items the words fit: buttons when the client draws them, the sentence otherwise.
                others = (choices.for_items(looked.get("other_rows"), looked.get("other_refs"),
                                            action.question or question, lang) if choices.enabled() else None)
                out.update(answer=self._with_reading(assumed, looked["answer_plain"] if others and draws_options
                                                     else looked["answer"]),
                           rows=looked["rows"], question_type=looked["question_type"].value, tool="lookup",
                           options=others)
                # No spec to continue from: a follow-up starts from the item this answer was read from.
                saved.update(action="lookup", spec=None, shown=looked["used"] or last.get("shown"))
                trace["path"] = "lookup"
            elif asked is not None:
                spec = action.spec
                out.update(answer=choices.as_html(asked, with_list=not draws_options), options=asked,
                           question_type=SUBJECT_TYPE[spec.subject].value, tool=f"builder:{spec.subject}")
                saved.update(action="query", spec=spec.model_dump(exclude_defaults=True), shown=[])
                trace["path"] = "options"
            elif action.action == "query" and result is not None and (
                    result["note"] is None or "could be" in result["note"]):
                spec = action.spec
                rows = result["rows"]
                if two:
                    # Both row sets, each row tagged with its side; the figures go in computed_by_code.
                    for side, part_spec, part in (("first", spec, result), ("second", two["spec"], two["result"])):
                        two["facts"][side]["filters"] = {
                            **{k: v for k, v in part_spec.model_dump(exclude_defaults=True).items()
                               if k not in ("person_words", "unsupported")}, **(part.get("matched") or {})}
                    rows = ([{"part": "first", **r} for r in result["rows"][:15]]
                            + [{"part": "second", **r} for r in two["result"]["rows"][:15]])
                    result = {**result, "rows": rows, "total": None, "total_amount": None,
                              "note": "The answer needs both parts. Their figures and the arithmetic between "
                                      "them are under computed_by_code: copy them, do not compute again.",
                              "matched": {**(result.get("matched") or {}),
                                          **{f"second {k}": v for k, v in (two["result"].get("matched") or {}).items()}}}
                state = self._write_from_result(state, action.question or question, spec, result,
                                                two["facts"] if two else None)
                out.update(answer=self._with_reading(assumed, state["answer"]),
                           question_type=state["question_type"].value, tool=state["tool"],
                           query=result["sql"], rows=result["rows"])
                saved.update(action="query", spec=spec.model_dump(exclude_defaults=True),
                             shown=chat_action.shown_items(result["rows"]))
                trace["path"] = "builder"
                if scope_line:
                    out["answer"] += f"\n<p>{html.escape(scope_line)}</p>"
                if scope_alt is not None:
                    out["options"] = scope_alt
                    if not draws_options:
                        # No buttons: the other reading as a closing line the user can answer in one word.
                        out["answer"] += f"\n<p>{html.escape(checks.other_reading_line(lang, scope_alt['items'][0]['label'].lower()))}</p>"
            else:
                # sql, a query the builder could not place, or a missing spec: text-to-SQL on the stand-alone question
                spec = action.spec
                qtype = SUBJECT_TYPE.get(spec.subject) if spec else TOPIC_TYPE.get(action.topic or "")
                state.update(current_question=action.question or question,
                             question_type=qtype or QuestionType.GENERAL_REQUEST)
                state["sql_context"] = chat_action.sql_context(
                    question, last, spec, values["people"], uid,
                    own=whose.get("part") or "any" if saved["asked_self"] else None, second=action.spec2)
                response = self.sql_only_workflow.invoke(state)
                query = response.get("current_query")
                asker = values["people"].get(uid)
                if (query and not saved["asked_self"]
                        and chat_action.sql_filters_to_asker(query.statement, asker, uid)):
                    # The "me" guard for text-to-SQL: the stand-alone question often names the asker ("Dem giup c"
                    # = "count for me", not "my tasks"). The same small question decides; when the message does
                    # not ask for the asker's rows, one more try from the raw message, told not to filter.
                    how = chat_action.keeps_self(self._whose_rows(question, conversation_id, asker, whose),
                                                 bool(last.get("asked_self")))
                    trace["self"] = how
                    if how != "dropped":
                        saved["asked_self"] = True
                    else:
                        self.logger.info(f"SQL kept only the asker's rows unasked; retrying: {question!r}")
                        retry = self.sql_only_workflow.invoke({
                            **state, "current_query": None, "attempts": 0, "error_message": None,
                            "sql_context": chat_action.sql_context(question, last, None, values["people"], None),
                            "current_question": f"{question}\n(Answer for the whole event. The person asking is "
                                                f"{asker or 'a team member'}; do not filter to them.)"})
                        if retry.get("current_query") and retry["current_query"].is_valid:
                            response, query = retry, retry["current_query"]
                rows = query.result if query and query.is_valid and isinstance(query.result, list) else []
                out.update(answer=self._with_reading(assumed, response.get("answer") or ""),
                           question_type=state["question_type"].value,
                           query=query.statement if query else None, rows=rows)
                saved.update(action="sql", spec=spec.model_dump(exclude_defaults=True) if spec else last.get("spec"),
                             shown=chat_action.shown_items(rows))
                trace["path"] = "sql"
                if (choices.enabled() and spec is not None and result is not None
                        and (result.get("open") or {}).get("how") == "near"):
                    # A name nothing has, with a few spelled close to it: the answer stands, and the close
                    # ones are offered under it.
                    out["options"] = choices.for_open_name(spec, result["open"], action.question or question, lang,
                                                           choices.people_details(grounded))
        except Exception as e:
            self.logger.exception(f"Chat {conversation_id} failed: {e}")
            return {**out, "answer": self.FAILED_ERROR, "options": None}
        return self._save_turn(conversation_id, question, out, saved, trace)

    def _save_turn(self, conversation_id: str, question: str, out: dict, saved: dict, trace: dict) -> dict:
        """The turn kept in memory with its state, for the next turn; the answer is returned either way."""
        if out.get("options"):
            # Kept with the turn, apply and all: the next turn of this conversation may pick from them.
            saved["options"] = out["options"]
            trace["options"] = {"mode": out["options"]["mode"], "items": len(out["options"]["items"])}
        try:
            self.memory.add_interaction(conversation_id, question, out["answer"], query=out["query"],
                                        question_type=out["question_type"], state=saved)
        except Exception as e:  # losing one turn of history must not lose the answer
            self.logger.error(f"Could not save chat turn for {conversation_id}: {e}")
        return out

    def _ask_topic(self, project: int, asker: str | None, lang) -> dict | None:
        """The question back for a first message that names nothing, with the event's parts as options."""
        try:
            return choices.for_topics(overview.event_overview(self.database, project), asker, lang)
        except Exception as e:  # the model's own handling of the message takes over
            self.logger.error(f"Topic question failed, the action step decides: {type(e).__name__}: {e}")
            return None

    def _read_item(self, action, message: str, grounded, values: dict, project: int, user: str, last: dict,
                   workspace_link: str, lang, conversation_id: str, items: list | None = None) -> dict:
        """A question about one item: search for candidates, read their full rows, answer from the one that
        holds the answer.

        Returns {find, candidates: [titles], used: [titles], found, rows, answer, question_type}; answer is
        None with a problem when nothing was found or a step failed, and the caller falls back to text-to-SQL.
        items: objects with kind and id, when the user picked the item (an option): no search then.
        other_rows / other_refs: the other items the words fit, for options; answer_plain is the answer
        without the sentence that names them."""
        find = (action.find or "").strip()
        out = {"find": find, "candidates": [], "used": [], "found": False, "rows": [], "answer": None,
               "question_type": QuestionType.TASK_REQUEST}
        index = getattr(grounded, "index", None)
        if index is None and items is None:
            return {**out, "problem": "no index (grounding failed)"}
        refs = []
        try:
            if items is None:
                rank = None
                if semantic.enabled() and getattr(self, "_meaning", None) is not None:
                    rank = lambda rows, text, k: self._meaning.rank(project, rows, text, k)  # noqa: E731
                # The user's words and the action step's naming of the thing: each finds what the other misses
                # ("that one" names nothing; the stand-alone naming drops a detail the notes hold).
                items = grounding.search_items([message, find, action.question or ""], index, rank,
                                               shown=last.get("shown"), people_hits=grounded.people)
            rows = query_builder.item_details(self.database, items, values, project_id=project,
                                              workspace_link=workspace_link, refs=refs)
        except Exception as e:
            self.logger.error(f"Lookup search failed for {message[:80]!r}: {type(e).__name__}: {e}")
            return {**out, "problem": f"search: {type(e).__name__}: {e}"[:200]}
        out["candidates"] = [str(r.get("title") or "") for r in rows]
        if not rows:
            return {**out, "problem": "no candidate"}
        rows, _ = cut_rows(rows, max_chars=20_000)
        numbered = [{"n": i + 1, **r} for i, r in enumerate(rows)]
        prompt = PromptTemplate(template=LOOKUP_ANSWER_PROMPT,
                                input_variables=["question", "message", "candidates", "language", "user", "today"])
        try:
            with traced("chat", "lookup_answer", {"question": action.question, "candidates": out["candidates"]},
                        subject_id=conversation_id, model=model_name(self.read_llm),
                        prompt=LOOKUP_ANSWER_PROMPT) as span:
                read = self.read_llm.with_structured_output(chat_action.LookupAnswer).invoke(prompt.format_prompt(
                    question=action.question or message, message=message, candidates=numbered, user=user,
                    language=answer_language(lang), today=query_builder.today_of(self.database).isoformat()))
                span.output = read.model_dump()
        except Exception as e:
            self.logger.error(f"Lookup answer failed for {message[:80]!r}: {type(e).__name__}: {e}")
            return {**out, "problem": f"answer: {type(e).__name__}: {e}"[:200]}
        text = (read.answer or "").strip()
        if not text:
            return {**out, "problem": "empty answer"}
        used = [rows[n - 1] for n in dict.fromkeys(read.used or []) if isinstance(n, int) and 1 <= n <= len(rows)]
        if used:
            out["question_type"] = KIND_TYPE.get(used[0]["kind"], QuestionType.TASK_REQUEST)
        # Other items the words fit as well: named after the answer, so one reading is not stated as the only one.
        taken = set(read.used or [])
        other_n = [n for n in dict.fromkeys(read.others or [])
                   if isinstance(n, int) and 1 <= n <= len(rows) and n not in taken]
        others = [str(rows[n - 1].get("title") or "") for n in other_n]
        plain = answer = text if text.startswith("<") else f"<p>{html.escape(text)}</p>"
        more = checks.other_items_line(lang, others) if used and read.found else ""
        if more:
            answer += f"\n<p><em>{html.escape(more)}</em></p>"
        shown = other_n[:3] if more else []
        return {**out, "used": [str(r.get("title") or "") for r in used], "found": bool(read.found),
                "others": others[:3] if more else [], "rows": used, "answer": answer, "answer_plain": plain,
                "other_rows": [rows[n - 1] for n in shown if n <= len(refs)],
                "other_refs": [refs[n - 1] for n in shown if n <= len(refs)]}

    def _overview_answer(self, action, message: str, project: int, user: str, lang, conversation_id: str,
                         part: dict | None = None) -> dict:
        """"How is the event going / what needs attention / what next": code computes the figures and the
        attention points (overview.py), one call writes the answer from them. Code also writes the first line
        (status_line: done of all, overdue, budget, a milestone's date) and, for "will we make it", the last
        one (the figures are no forecast). Returns {answer, rows, shown, points, errors, verdict}; answer is
        None with a `problem` when no figure could be read. If the writing call fails, the points are sent as
        a plain list, so the user still gets the facts."""
        out = {"answer": None, "rows": [], "shown": [], "points": []}
        try:
            if part is not None:
                # part: {rows, scope, total, counts} - the open tasks of one part of the event, and the count
                # of all its tasks by status (see scoped_overview and part_figures)
                today = query_builder.today_of(self.database)
                extra = overview.part_figures(self.database, project, today, part["scope"], part.get("counts"))
                figures = overview.scoped_overview(part["rows"], today, part["scope"], extra)
                if part.get("total"):
                    figures["tasks"]["open"] = int(part["total"])   # the list stopped at the row cap
            else:
                figures = overview.event_overview(self.database, project)
            points = overview.attention_points(figures, overview.advice_focus(message))
        except Exception as e:
            out["problem"] = f"overview: {type(e).__name__}: {e}"[:200]
            return out
        out["errors"] = sorted(figures.get("errors") or {})
        parts = [k for k in figures if k not in ("today", "project_id", "errors")]
        if not parts:
            out["problem"] = f"no part of the overview could be read: {', '.join(out['errors']) or 'none'}"
            return out
        out["points"] = [p["kind"] for p in points]
        out["rows"] = [[p["kind"], p["fact"]] for p in points]
        out["shown"] = [str(r["title"]) for p in points for r in p.get("rows") or [] if r.get("title")][:15]
        if part is not None:
            out["shown"] = [str(r["title"]) for r in figures["open_tasks"] if r.get("title")][:15]
        facts = "\n".join(f"- {p['fact']}" for p in points) or "(none)"
        # The base figures are written by code above the answer, so they are there and right every time.
        line = " ".join(x for x in (overview.status_line(figures, lang),
                                    overview.ranking_line(points[0] if points else None, lang)) if x)
        if line:
            figures["shown_above"] = line
        prompt = PromptTemplate(template=OVERVIEW_ANSWER_PROMPT,
                                input_variables=["question", "message", "points", "figures", "language", "user", "today"])
        try:
            with traced("chat", "overview_answer", {"question": action.question, "points": out["points"]},
                        subject_id=conversation_id, model=model_name(self.answer_llm),
                        prompt=OVERVIEW_ANSWER_PROMPT) as span:
                text = self.answer_llm.invoke(prompt.format_prompt(
                    question=action.question or message, message=message, points=facts, user=user,
                    figures=json.dumps(figures, ensure_ascii=False, default=str)[:12_000],
                    language=answer_language(lang), today=figures.get("today"))).content
                span.output = text
            out["answer"] = (text or "").strip() or None
        except Exception as e:
            self.logger.error(f"Overview answer failed for {conversation_id}, sending the points as a list: "
                              f"{type(e).__name__}: {e}")
            out["problem"] = f"answer: {type(e).__name__}: {e}"[:200]
        if out["answer"] is None:
            items = "".join(f"<li>{html.escape(p['fact'])}</li>" for p in points)
            out["answer"] = f"<ul>{items}</ul>" if items else None
            if out["answer"] is None and not line:
                out.setdefault("problem", "answer: empty and no attention point to list")
                return out
        out["answer"] = "\n".join(x for x in (f"<p>{html.escape(line)}</p>" if line else "", out["answer"] or "") if x)
        if overview.asks_verdict(message):
            # "Will we make it": the figures say where things stand; code says once that they are no forecast.
            out["answer"] += f"\n<p><em>{html.escape(overview.verdict_note(lang))}</em></p>"
            out["verdict"] = True
        return out

    @staticmethod
    def _with_reading(assumed: str, answer: str) -> str:
        """The answer with the reading it was given for as its first line (nothing added when none was taken)."""
        return f"<p><em>{html.escape(assumed)}</em></p>\n{answer}" if assumed and answer else answer

    def _answer_each_namesake(self, spec, result: dict, grounded, values: dict, project: int, uid,
                              workspace_link: str, lang) -> tuple | None:
        """A name several people share, decided by code (see the product rule in checks.py).

        Returns (spec, result, reading) or None when the name is not open. The earlier turn names one of them:
        that person, with the reading said. A few people and a short answer: the rows of each, marked with
        for_person. Otherwise the builder's question back stands, with the number of rows behind each name."""
        note = result.get("note") or ""
        if "could be" not in note or not (spec.person or "").strip() or spec.subject not in ("tasks", "expenses"):
            return None
        try:
            names = query_builder.people_named(spec.person, values["people"])
            if not 2 <= len(names) <= checks.ASSUME_MAX_PEOPLE:
                return None
            hit = next((p for p in (grounded.people if grounded else []) if p.likely is not None
                        and p.likely.name in names), None)
            if hit is not None:
                one = spec.model_copy(update={"person": hit.likely.name})
                ran = self._run_spec(one, values, project, uid, workspace_link)
                if ran["note"] is None:
                    said = (f"{spec.person} = {hit.likely.name}")
                    return one, ran, checks.assumption_line(lang, said)
                return None
            runs = [(n, self._run_spec(spec.model_copy(update={"person": n}), values, project, uid, workspace_link))
                    for n in names]
            if any(r["note"] for _, r in runs):
                return None
            sizes = ", ".join(f"{n} ({len(r['rows'])} rows)" for n, r in runs)
            if sum(len(r["rows"]) for _, r in runs) > checks.ASSUME_MAX_ROWS:
                behind = {**(result.get("open") or {}), "sizes": {n: len(r["rows"]) for n, r in runs}}
                return spec, {**result, "open": behind if behind.get("candidates") else None,
                              "note": f"'{spec.person}' could be {sizes}. Ask which one in one short"
                                      " line that names them with these sizes."}, ""
            rows = [{"for_person": n, **row} if isinstance(row, dict) else row for n, r in runs for row in r["rows"]]
            empty = [n for n, r in runs if not r["rows"]]
            return spec, {**runs[0][1], "rows": rows, "note": (
                f"'{spec.person}' could be {' or '.join(names)}; the rows already answer for each of them"
                " (column for_person)." + (f" No rows for {', '.join(empty)}." if empty else ""))}, ""
        except Exception as e:  # the builder's question back still stands
            self.logger.error(f"Namesake rule failed for {spec.person!r}: {type(e).__name__}: {e}")
            return None

    def _ground(self, question: str, project: int, uid, context: str = ""):
        """What the message points to in this event's data (grounding.py); None when it fails, and the
        action step then works from the prompt's lists alone, as before. context is the earlier turn's
        question and shown items: it settles a name or an amount that several rows share."""
        try:
            index = grounding.build_index(self.database, project)
            nearest = None
            if semantic.enabled():
                if getattr(self, "_meaning", None) is None:
                    self._meaning = semantic.MeaningIndex(embeddings)
                nearest = lambda rows, message, skip: self._meaning.nearest(project, rows, message, skip)  # noqa: E731
            found = grounding.ground(question, index, query_builder.today_of(self.database), uid, context, nearest)
            found.index = index   # lookup searches the same rows again, with the action step's wording
            return found
        except Exception as e:
            self.logger.error(f"Grounding failed for {question[:80]!r}: {type(e).__name__}: {e}")
            return None

    def _calendar_text(self, milestone_dates: dict | None = None) -> str:
        """Today's dates for the SQL prompt: without them the model guessed the year (2024) and lost every row."""
        c = query_builder.calendar(query_builder.today_of(self.database))
        milestones = "; ".join(f"{t} = {d}" for t, d in (milestone_dates or {}).items())
        return (f"\nCalendar: today is {c['today']} ({c['weekday']}). A week ago {c['week_ago']}."
                f" This week {c['week_start']} to {c['week_end']}."
                f" This month {c['month_start']} to {c['month_end']}. Last month {c['last_month_start']} to"
                f" {c['last_month_end']}. A month named without a year is in {c['today'][:4]} unless that is after"
                f" this month and the question is about the past."
                + (f" Milestone dates (\"until the wedding day\" ends on that date): {milestones}." if milestones else "")
                + "\n")

    @staticmethod
    def _cap_note(result: dict) -> str | None:
        """Told to the answer writer when the builder's row cap cut the list: it must give the real total."""
        total, shown = result.get("total"), len(result.get("rows") or [])
        if not total:
            return None
        amount = result.get("total_amount")
        return (f"{total} rows match in all; only the first {shown} are listed here. State the total ({total}"
                + (f", amount {float(amount):,.0f}" if amount is not None else "")
                + f") and say that the first {shown} are shown.")

    def _run_spec(self, spec, values: dict, project: int, uid, workspace_link: str) -> dict:
        try:
            return query_builder.run(spec, self.database, values, project_id=project, user_id=uid,
                                     workspace_link=workspace_link)
        except Exception as e:  # a builder bug must not lose the turn: text-to-SQL takes over
            self.logger.error(f"Query builder failed on {spec.model_dump(exclude_defaults=True)}: {type(e).__name__}: {e}")
            return {"sql": None, "params": {}, "rows": [], "matched": {}, "note": f"builder error: {type(e).__name__}"}
