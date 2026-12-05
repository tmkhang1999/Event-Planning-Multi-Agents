"""Chat about one PlanZ project: the model writes SQL, code checks it, the database answers.

Flow: resolve the question against recent history (skipped on the first turn) -> classify -> pick a fixed
query (chat_tools; PLANZ_CHAT_TOOLS=off skips it) -> if none fits, generate SQL -> check it in code (sql_guard: one read-only SELECT, allowed tables, this project only, LIMIT) -> run it.
A query that fails the checks or the database goes back to the model with the exact reason, up to
max_attempts times; then the user gets a plain error. Each model step and each run is traced ('chat').
"""
import html
import logging
import os
import re

import sqlglot
from langchain.prompts import PromptTemplate, ChatPromptTemplate, SystemMessagePromptTemplate, HumanMessagePromptTemplate
from langchain_community.vectorstores import FAISS
from langgraph.graph import StateGraph, END
from langgraph.graph.state import CompiledStateGraph

from modules.services import common
from modules.services.common import create_few_shot_prompt_template
from modules.services.trace_store import model_name, traced
from . import chat_action, chat_tools, query_builder
from .examples import sql_examples
from .memory import ConversationMemory
from .models import ClassificationOutput, QueryResponse, Query, QuestionType, SQLState, SchemaRelevance
from .prompt import *
from .sql_guard import GUARD_CHECKS, check_sql, cut_rows, parse_project_id
from .value_hints import TEXT_COLUMNS, named_values, suggest
from modules.services.llm import chat_model, embeddings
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


class EventChatbot:
    def __init__(self, MODEL_NAME, database, tables=None, memory: ConversationMemory | None = None):
        """tables: tables the model may query; defaults to the tables the SQLDatabase was opened with."""
        self.database = database
        self.tables = list(tables or database.get_usable_table_names())
        self.memory = memory or ConversationMemory()
        self.sql_workflow = self._create_workflow()
        self.sql_only_workflow = self._create_sql_workflow()
        self.logger = self._setup_logging()

        self.MAX_ATTEMPTS_DEFAULT = 3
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
        self.query_llm = chat_model(MODEL_NAME, temperature=0.7, role="sql", verbose=True)
        self.schema_llm = chat_model(MODEL_NAME, temperature=0.5, role="fast", verbose=True)
        self.answer_llm = chat_model(MODEL_NAME, temperature=0.5, verbose=True)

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
        instructions += self._calendar_text()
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

        guard = check_sql(query.statement, project_id=state["project_id"], allowed_tables=self.tables)
        error = None
        with traced("chat", "execute_query", {"sql": query.statement, "attempt": attempts + 1},
                    subject_id=state.get("conversation_id")) as span:
            failed = {p["check"]: p["detail"] for p in guard["problems"]}
            for name in GUARD_CHECKS:
                span.check(name, name not in failed, failed.get(name))
            if guard["ok"]:
                try:
                    query.result = self.database._execute(guard["sql"])
                    query.statement = guard["sql"]
                    span.check("runs", True)
                    span.output = {"rows": len(query.result), "added_limit": guard["added_limit"]}
                    hints = self._value_hints(state, query) if not query.result else []
                    span.check("named_values_found", not hints,
                               "; ".join(f"{h['value']} -> {h['closest']}" for h in hints) or None)
                    if hints:
                        error = "value_not_found: the query ran but returned 0 rows. " + "; ".join(
                            f"{h['table']}.{h['column']} = '{h['value']}' matches nothing in this project, "
                            f"closest: {', '.join(repr(c) for c in h['closest'])}" for h in hints) + \
                            ". If one of these is what the user meant, use it; keep everything else."
                except Exception as e:  # the database's own error goes back to the model
                    error = f"database error: {e}"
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
            state["tables_info"] = self.database.get_table_info(relevant)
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
                            workspace_link: str) -> dict:
        """The answer plus the final SQL, its rows and the question type (used by the gold-set eval)."""
        out = {"answer": "", "query": None, "rows": [], "question_type": None, "tool": None}
        try:
            project = parse_project_id(project_id)
        except ValueError as e:
            self.logger.error(f"Refused chat {conversation_id}: {e}")
            return {**out, "answer": self.INVALID_PROJECT_ERROR}
        if chat_flow() == "action":
            return self._answer_action(conversation_id, question, project, user_id, workspace_link)
        return self._answer_legacy(conversation_id, question, project, user_id, workspace_link,
                                   detect_language(question))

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
                    subject_id=conversation_id, model=model_name(self.tool_llm),
                    prompt=chat_action.ACTION_PROMPT) as span:
            action = self.tool_llm.with_structured_output(chat_action.ChatAction).invoke(
                ChatPromptValue(messages=messages))
            span.output = action.model_dump()
        return action

    def _answer_action(self, conversation_id: str, question: str, project: int, user_id, workspace_link: str) -> dict:
        """One decision step, at most one revision after looking at the result, then the answer."""
        out = {"answer": "", "query": None, "rows": [], "question_type": None, "tool": None}
        last = self.memory.last_state(conversation_id)
        lang = detect_language(question) or last.get("lang")
        uid = int(user_id) if str(user_id or "").strip().isdigit() else None
        state = {"conversation_id": conversation_id, "original_question": question, "current_question": question,
                 "project_id": project, "user_id": user_id, "workspace_link": workspace_link,
                 "max_attempts": self.MAX_ATTEMPTS_DEFAULT, "attempts": 0, "current_query": None,
                 "error_message": None, "values_checked": False, "tool": None, "tool_note": None,
                 "tool_matched": None, "requires_clarification": False, "suggested_clarification": "",
                 "language": lang, "context_window": self.CONTEXT_WINDOW, "history_context": ""}
        saved = {"lang": lang, "asked_self": chat_action.asks_about_self(question)}
        try:
            values = query_builder.project_values(self.database, project)
            system = (chat_action.ACTION_PROMPT.format(language=answer_language(lang))
                      + query_builder.prompt_text(values, query_builder.today_of(self.database)))
            history = self.memory.get_formatted_history(conversation_id, limit=3, max_answer_chars=200)
            user = values["people"].get(uid, "a team member not on any task") if uid is not None else "unknown"
            human = chat_action.state_text(history, last, user, question)
            try:
                action = self._act(system, human, conversation_id)
            except Exception as e:
                # A timeout or a broken structured answer from the action step: the older flow (rewrite,
                # classify, pick) still answers, so the user never gets an error for this alone.
                self.logger.error(f"Action step failed for {conversation_id}, using the legacy flow: "
                                  f"{type(e).__name__}: {e}")
                return self._answer_legacy(conversation_id, question, project, user_id, workspace_link, lang)
            result = None
            if action.action == "query" and action.spec is not None:
                team = chat_action.drop_unasked_self(action.spec, question, bool(last.get("asked_self")),
                                                     values["people"].get(uid))
                if team is not None:
                    self.logger.info(f"Dropped a 'me' filter the message did not ask for: {question!r}")
                    action.spec = team
                short = chat_action.narrow_to_said_name(action.spec, question, values["people"],
                                                        (last.get("spec") or {}).get("person"),
                                                        action.person_because, history)
                if short is not None:
                    self.logger.info(f"Person cut back to the name the user said ({short.person!r}): {question!r}")
                    action.spec = short
                result = self._run_spec(action.spec, values, project, uid, workspace_link)
                problem = chat_action.observation(action.spec, result)
                loose = chat_action.title_only(action.spec) if problem else None
                if loose is not None:
                    # The model often adds person/status/dates nobody asked for; a named task wins over them.
                    retry = self._run_spec(loose, values, project, uid, workspace_link)
                    if retry["rows"]:
                        self.logger.info(f"Empty spec relaxed to title only: {loose.text!r}")
                        action.spec, result, problem = loose, retry, None
                if problem:
                    extra = (f"Observation: {problem}\nYour spec was {action.spec.model_dump_json(exclude_defaults=True)}."
                             " If the spec misread the message, return a corrected action. If the result is truly"
                             " the answer (e.g. nothing is overdue), return the same spec.")
                    revised = self._act(system, human, conversation_id, extra)
                    self.logger.info(f"Action revised after observation ({problem}): {revised.action}")
                    action = revised
                    result = (self._run_spec(action.spec, values, project, uid, workspace_link)
                              if action.action == "query" and action.spec is not None else None)
            saved["question"] = action.question

            if action.action in ("reply", "clarify"):
                text = (action.reply or "").strip() or ("Bạn có thể nói rõ hơn được không?" if lang == "vi"
                                                         else "Could you say a bit more about what you need?")
                out.update(answer=f"<p>{html.escape(text)}</p>", question_type=QuestionType.NON_PROJECT.value)
                saved.update(action=action.action, spec=last.get("spec"), shown=last.get("shown"))
            elif action.action == "query" and result is not None and (
                    result["note"] is None or "could be" in result["note"]):
                spec = action.spec
                state.update(current_question=action.question or question, question_type=SUBJECT_TYPE[spec.subject],
                             tool=f"builder:{spec.subject}", tool_note=result["note"], tool_matched=result["matched"],
                             current_query=Query(statement=result["sql"] or "", is_valid=True, result=result["rows"],
                                                 reasoning=f"Query builder: {spec.model_dump(exclude_defaults=True)}"))
                state = self.generate_answer(state)
                out.update(answer=state["answer"], question_type=state["question_type"].value, tool=state["tool"],
                           query=result["sql"], rows=result["rows"])
                saved.update(action="query", spec=spec.model_dump(exclude_defaults=True),
                             shown=chat_action.shown_items(result["rows"]))
            else:
                # sql, a query the builder could not place, or a missing spec: text-to-SQL on the stand-alone question
                spec = action.spec
                qtype = SUBJECT_TYPE.get(spec.subject) if spec else TOPIC_TYPE.get(action.topic or "")
                state.update(current_question=action.question or question,
                             question_type=qtype or QuestionType.GENERAL_REQUEST)
                response = self.sql_only_workflow.invoke(state)
                query = response.get("current_query")
                asker = values["people"].get(uid)
                if (query and not saved["asked_self"] and not last.get("asked_self")
                        and chat_action.sql_filters_to_asker(query.statement, asker, uid)):
                    # The "me" guard for text-to-SQL: the stand-alone question often names the asker ("Dem giup c"
                    # = "count for me", not "my tasks"). One more try from the raw message, told not to.
                    self.logger.info(f"SQL kept only the asker's rows unasked; retrying: {question!r}")
                    retry = self.sql_only_workflow.invoke({
                        **state, "current_query": None, "attempts": 0, "error_message": None,
                        "current_question": f"{question}\n(Answer for the whole event. The person asking is "
                                            f"{asker or 'a team member'}; do not filter to them.)"})
                    if retry.get("current_query") and retry["current_query"].is_valid:
                        response, query = retry, retry["current_query"]
                rows = query.result if query and query.is_valid and isinstance(query.result, list) else []
                out.update(answer=response.get("answer") or "", question_type=state["question_type"].value,
                           query=query.statement if query else None, rows=rows)
                saved.update(action="sql", spec=spec.model_dump(exclude_defaults=True) if spec else last.get("spec"),
                             shown=chat_action.shown_items(rows))
        except Exception as e:
            self.logger.exception(f"Chat {conversation_id} failed: {e}")
            return {**out, "answer": self.FAILED_ERROR}
        try:
            self.memory.add_interaction(conversation_id, question, out["answer"], query=out["query"],
                                        question_type=out["question_type"], state=saved)
        except Exception as e:  # losing one turn of history must not lose the answer
            self.logger.error(f"Could not save chat turn for {conversation_id}: {e}")
        return out

    def _calendar_text(self) -> str:
        """Today's dates for the SQL prompt: without them the model guessed the year (2024) and lost every row."""
        c = query_builder.calendar(query_builder.today_of(self.database))
        return (f"\nCalendar: today is {c['today']} ({c['weekday']}). This week {c['week_start']} to {c['week_end']}."
                f" This month {c['month_start']} to {c['month_end']}. Last month {c['last_month_start']} to"
                f" {c['last_month_end']}. A month named without a year is in {c['today'][:4]} unless that is after"
                f" this month and the question is about the past.\n")

    def _run_spec(self, spec, values: dict, project: int, uid, workspace_link: str) -> dict:
        try:
            return query_builder.run(spec, self.database, values, project_id=project, user_id=uid,
                                     workspace_link=workspace_link)
        except Exception as e:  # a builder bug must not lose the turn: text-to-SQL takes over
            self.logger.error(f"Query builder failed on {spec.model_dump(exclude_defaults=True)}: {type(e).__name__}: {e}")
            return {"sql": None, "params": {}, "rows": [], "matched": {}, "note": f"builder error: {type(e).__name__}"}
