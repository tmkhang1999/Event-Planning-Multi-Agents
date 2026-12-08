"""The chat SQL agent: the read-only guard, project scoping, conversation memory and the retry loop.

Written before the code (test-first). The database is a small SQLite file behind LangChain's SQLDatabase,
so no MySQL server or OpenAI key is needed.
"""
import html
import re
import sqlite3

import pytest
from langchain_core.example_selectors import BaseExampleSelector
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from conftest import import_graph_module

guard = import_graph_module("modules.services.graphs.event_database.sql_guard")
memory_mod = import_graph_module("modules.services.graphs.event_database.memory")
examples_mod = import_graph_module("modules.services.graphs.event_database.examples")

TABLES = ["planz_budgets", "planz_currency", "planz_expenses", "planz_milestones", "planz_projects",
          "planz_roles", "planz_roles_in_project", "planz_settings", "planz_tasks", "planz_users"]


def check(sql, project_id=7):
    return guard.check_sql(sql, project_id=project_id, allowed_tables=TABLES)


def codes(result):
    return sorted({p["check"] for p in result["problems"]})


# ---------- guard: what is allowed ----------

def test_plain_select_gets_a_limit():
    r = check("select title from planz_tasks where project_id = 7")
    assert r["ok"] and r["added_limit"]
    assert r["sql"].rstrip().endswith(f"LIMIT {guard.MAX_ROWS}")


def test_existing_limit_and_trailing_semicolon_are_kept():
    r = check("SELECT title FROM planz_tasks WHERE project_id = '7' LIMIT 5;")
    assert r["ok"] and not r["added_limit"] and r["sql"].count("LIMIT") == 1 and ";" not in r["sql"]


def test_cte_is_allowed_and_cte_names_are_not_tables():
    sql = """WITH totals AS (SELECT SUM(budget) AS b FROM planz_budgets WHERE project_id = 7)
             SELECT b FROM totals"""
    assert check(sql)["ok"]


def test_project_row_by_id():
    assert check("SELECT name FROM planz_projects WHERE id = 7")["ok"]
    assert codes(check("SELECT name FROM planz_projects WHERE id = 8")) == ["wrong_project"]
    assert check("SELECT p.name FROM planz_projects p WHERE p.id = 7")["ok"]


# ---------- guard: what is refused ----------

@pytest.mark.parametrize("sql,expected", [
    ("DELETE FROM planz_tasks WHERE project_id = 7", "not_select"),
    ("UPDATE planz_tasks SET deleted = 1 WHERE project_id = 7", "not_select"),
    ("SELECT 1 FROM planz_tasks WHERE project_id = 7; DROP TABLE planz_tasks", "multiple_statements"),
    ("SELECT user, authentication_string FROM mysql.user WHERE project_id = 7", "unknown_table"),
    ("SELECT * FROM information_schema.tables WHERE project_id = 7", "unknown_table"),
    # sqlglot cannot parse INTO OUTFILE today, so it is refused as parse_error; Into is checked if it ever parses.
    ("SELECT title FROM planz_tasks WHERE project_id = 7 INTO OUTFILE '/tmp/x'", ("forbidden_operation", "parse_error")),
    ("SELECT title FROM planz_tasks WHERE project_id = 7 OR 1 = 1", "no_project_filter"),
    # Seen with qwen2.5-coder:7b: the OR lets other projects in, and the subquery's filter must not count.
    ("SELECT SUM(amount), (SELECT currency_symbol FROM planz_currency WHERE project_id = 7 LIMIT 1) "
     "FROM planz_expenses WHERE project_id = 7 AND title LIKE '%catering%' OR title LIKE '%food%'",
     "no_project_filter"),
    ("SELECT SLEEP(10) FROM planz_tasks WHERE project_id = 7", "forbidden_function"),
    ("SELECT LOAD_FILE('/etc/passwd') FROM planz_tasks WHERE project_id = 7", "forbidden_function"),
    ("SELECT title FROM planz_tasks", "no_project_filter"),
    ("SELECT title FROM planz_tasks WHERE project_id = 8", "wrong_project"),
    ("SELECT title FROM planz_tasks WHERE project_id IN (7, 8)", "wrong_project"),
    ("SELECT title FROM planz_tasks WHERE project_id = 7 OR project_id = 9", "wrong_project"),
    ("SELEC title FROM", "parse_error"),
    ("", "parse_error"),
])
def test_refused(sql, expected):
    r = check(sql)
    expected = expected if isinstance(expected, tuple) else (expected,)
    assert not r["ok"] and set(expected) & set(codes(r))
    assert all(p["detail"].isascii() for p in r["problems"])


def test_or_inside_parentheses_is_fine():
    assert check("SELECT title FROM planz_tasks WHERE project_id = 7 AND (title LIKE '%a%' OR title LIKE '%b%')")["ok"]


def test_keywords_inside_strings_are_not_refused():
    # The old substring check refused these; the parser knows they are plain text.
    assert check("SELECT title FROM planz_tasks WHERE project_id = 7 AND title LIKE '%update venue%'")["ok"]


def test_every_check_is_listed():
    assert set(guard.GUARD_CHECKS) == {"parse_error", "multiple_statements", "not_select", "forbidden_operation",
                                       "unknown_table", "forbidden_function", "no_project_filter",
                                       "wrong_project"}


# ---------- few-shot examples ----------

def _filled(query):
    q = query.replace("{workspace_link}", "https://app.example/tasks/").replace("{user_id}", "5")
    return re.sub(r"\bX\b", "7", q)


@pytest.mark.parametrize("example", examples_mod.sql_examples, ids=lambda e: e["input"][:40])
def test_every_example_passes_the_guard(example):
    """The model copies these; a broken example teaches broken SQL."""
    r = check(_filled(example["query"]))
    assert r["ok"], r["problems"]
    assert example["project_id"] == "X"


def test_examples_load_from_any_working_directory(tmp_path, monkeypatch):
    import importlib
    monkeypatch.chdir(tmp_path)
    assert importlib.reload(examples_mod).sql_examples


# ---------- inputs and outputs ----------

@pytest.mark.parametrize("value,expected", [(7, 7), ("7", 7), (" 12 ", 12)])
def test_project_id_is_an_integer(value, expected):
    assert guard.parse_project_id(value) == expected


@pytest.mark.parametrize("value", ["7 OR 1=1", "", None, 0, -3, True, "1e3", 7.5])
def test_bad_project_id_is_refused(value):
    with pytest.raises(ValueError):
        guard.parse_project_id(value)


def test_rows_for_the_answer_are_cut_with_a_note():
    rows = [{"title": "x" * 100, "id": i} for i in range(200)]
    kept, note = guard.cut_rows(rows, max_chars=2_000)
    assert 0 < len(kept) < 200 and "200" in note and str(len(kept)) in note
    assert guard.cut_rows(rows[:3]) == (rows[:3], None)


# ---------- conversation memory ----------

def test_memory_survives_a_restart(tmp_path):
    path = str(tmp_path / "m.sqlite")
    memory_mod.ConversationMemory(path).add_interaction("c1", "Show late tasks", "<p>2 late</p>",
                                                        query="SELECT 1", question_type="task_request")
    again = memory_mod.ConversationMemory(path)
    turn = again.get_conversation_history("c1")[0]
    assert (turn["user_message"], turn["query"], turn["question_type"]) == ("Show late tasks", "SELECT 1",
                                                                             "task_request")
    assert again.get_conversation_history("other") == []


def test_history_is_recent_last_and_answers_are_short_plain_text(tmp_path):
    memory = memory_mod.ConversationMemory(str(tmp_path / "m.sqlite"))
    for i in range(8):
        memory.add_interaction("c1", f"q{i}", f"<ol><li>{'a' * 2000}</li></ol>" if i == 7 else f"<p>a{i}</p>")
    history = memory.get_conversation_history("c1", limit=3)
    assert [t["user_message"] for t in history] == ["q5", "q6", "q7"]
    text = memory.get_formatted_history("c1", limit=3)
    assert "<" not in text and "User: q7" in text and len(text) < 1_000


def test_old_turns_are_pruned(tmp_path):
    memory = memory_mod.ConversationMemory(str(tmp_path / "m.sqlite"), keep_per_conversation=4)
    for i in range(10):
        memory.add_interaction("c1", f"q{i}", "a")
    assert [t["user_message"] for t in memory.get_conversation_history("c1", limit=50)] == ["q6", "q7", "q8", "q9"]


# ---------- the graph ----------

class NoExamples(BaseExampleSelector):
    def add_example(self, example):
        return None

    def select_examples(self, input_variables):
        return []


class FakeLLM:
    """Structured answers by schema name (one per call, the last repeats); text answers from a function."""
    model_name = "fake-model"

    def __init__(self, structured, text=lambda prompt: "<p>ok</p>"):
        self.structured, self.text, self.calls = {k: list(v) for k, v in structured.items()}, text, []

    def with_structured_output(self, schema, **kw):
        def run(prompt_value):
            self.calls.append((schema.__name__, prompt_value.to_string()))
            answers = self.structured[schema.__name__]
            return answers.pop(0) if len(answers) > 1 else answers[0]
        return RunnableLambda(run)

    def invoke(self, prompt):
        prompt = prompt.to_string() if hasattr(prompt, "to_string") else str(prompt)
        self.calls.append(("text", prompt))
        return AIMessage(content=self.text(prompt))


@pytest.fixture
def db(tmp_path):
    from langchain_community.utilities import SQLDatabase
    path = tmp_path / "planz.sqlite"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE planz_users (id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT);
        CREATE TABLE planz_tasks (id INTEGER PRIMARY KEY, title TEXT, project_id INTEGER, assigned_to INTEGER,
                                  status_id INTEGER, deleted INTEGER);
        CREATE TABLE planz_budgets (id INTEGER PRIMARY KEY, title TEXT, project_id INTEGER, budget REAL);
        INSERT INTO planz_users VALUES (1, 'Lan', 'Nguyen'), (2, 'Minh', 'Tran');
        INSERT INTO planz_tasks VALUES (1, 'Book venue', 7, 1, 1, 0), (2, 'Print cards', 7, 2, 2, 0),
                                       (3, 'Other project task', 8, 1, 1, 0);
        INSERT INTO planz_budgets VALUES (1, 'Venue', 7, 100), (2, 'Other', 8, 50);
    """)
    con.commit()
    con.close()
    return SQLDatabase.from_uri(f"sqlite:///{path.as_posix()}")


def _models():
    return import_graph_module("modules.services.graphs.event_database.models")


def _classified(kind="TASK_REQUEST", answer=""):
    m = _models()
    return m.ClassificationOutput(question_type=getattr(m.QuestionType, kind), requires_clarification=False,
                                  suggested_clarification="", answer=answer)


def _query(sql):
    return _models().QueryResponse(statement=sql, reasoning="r")


def _schema(*tables):
    return _models().SchemaRelevance(relevant_tables=list(tables), reasoning="r")


def _bot(monkeypatch, tmp_path, db, llm, builder=False, flow="legacy"):
    import modules.services.common as common
    monkeypatch.setattr(common, "create_example_selector", lambda *a, **k: NoExamples())
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    # Most tests below script the older flow step by step; the action flow has its own tests at the end.
    monkeypatch.setenv("PLANZ_CHAT_FLOW", flow)
    if not builder:
        # These tests script the older fixed queries (ToolChoice); the builder has its own tests below.
        monkeypatch.setenv("PLANZ_CHAT_BUILDER", "off")
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    bot = mod.EventChatbot("gpt-4o-mini", db, memory=memory_mod.ConversationMemory(str(tmp_path / "m.sqlite")))
    bot.classify_llm = bot.tool_llm = bot.query_llm = bot.schema_llm = bot.answer_llm = bot.read_llm = llm
    return bot


GOOD = "SELECT title FROM planz_tasks WHERE project_id = 7 AND deleted = 0"


def test_first_turn_skips_the_resolver_and_answers_from_rows(monkeypatch, tmp_path, db):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    assert bot.execute_workflow("c1", "Show all tasks", "7", 1, "https://app.example/") == "<p>ok</p>"
    text_prompts = [p for kind, p in llm.calls if kind == "text"]
    assert len(text_prompts) == 1 and "Book venue" in text_prompts[0]  # only the answer step used text
    assert "Other project task" not in text_prompts[0]


def test_follow_up_is_resolved_with_history(monkeypatch, tmp_path, db):
    def text(prompt):
        return "<p>ok</p>" if "Query Details" in prompt else "Show to-do tasks of Lan Nguyen"
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]}, text)
    bot = _bot(monkeypatch, tmp_path, db, llm)
    bot.execute_workflow("c1", "Show tasks of Lan", "7", 1, "")
    bot.execute_workflow("c1", "only the to-do ones", "7", 1, "")
    resolve = [p for kind, p in llm.calls if kind == "text" and "only the to-do ones" in p and "Query Details" not in p]
    assert len(resolve) == 1 and "Show tasks of Lan" in resolve[0]
    turns = bot.memory.get_conversation_history("c1")
    assert turns[-1]["question_type"] == "task_request" and turns[-1]["query"].startswith("SELECT")


def test_failed_query_is_retried_and_the_old_error_is_cleared(monkeypatch, tmp_path, db):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema("planz_tasks")],
                   "QueryResponse": [_query("SELECT no_such_column FROM planz_tasks WHERE project_id = 7"),
                                     _query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    answer = bot.execute_workflow("c1", "Show all tasks", "7", 1, "")
    assert answer == "<p>ok</p>"
    fix_prompt = [p for kind, p in llm.calls if kind == "QueryResponse"][1]
    assert "no_such_column" in fix_prompt and "planz_tasks" in fix_prompt


def test_unsafe_sql_never_reaches_the_db_and_the_loop_stops(monkeypatch, tmp_path, db):
    seen = []
    real = db._execute
    monkeypatch.setattr(db, "_execute", lambda sql, *a, **k: seen.append(sql) or real(sql, *a, **k))
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema()],
                   "QueryResponse": [_query("DELETE FROM planz_tasks WHERE project_id = 7")]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    answer = bot.execute_workflow("c1", "Delete my tasks", "7", 1, "")
    assert answer == bot.MAX_ATTEMPTS_ERROR and not any("DELETE" in str(sql).upper() for sql in seen)
    assert len([1 for kind, _ in llm.calls if kind == "QueryResponse"]) == 3


def test_other_projects_are_blocked(monkeypatch, tmp_path, db):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema("planz_tasks")],
                   "QueryResponse": [_query("SELECT title FROM planz_tasks WHERE project_id = 8"), _query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    bot.execute_workflow("c1", "Show tasks", "7", 1, "")
    answer_prompt = next(p for kind, p in llm.calls if kind == "text")
    assert "Other project task" not in answer_prompt
    fix_prompt = [p for kind, p in llm.calls if kind == "QueryResponse"][1]
    assert "wrong_project" in fix_prompt


def test_name_lookup_uses_a_bound_parameter(monkeypatch, tmp_path, db):
    calls = []
    real = db.run
    monkeypatch.setattr(db, "run", lambda cmd, *a, **k: calls.append((cmd, k.get("parameters"))) or real(cmd, *a, **k))
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    bot.execute_workflow("c1", "Tasks of Lan", "7", 1, "")
    cmd, params = calls[0]
    assert "7" not in cmd and params == {"project_id": 7}
    assert "Lan" in next(p for kind, p in llm.calls if kind == "QueryResponse")


def test_bad_project_id_is_refused_before_any_model_call(monkeypatch, tmp_path, db):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    answer = bot.execute_workflow("c1", "Show tasks", "7 OR 1=1", 1, "")
    assert "project" in answer.lower() and llm.calls == []


def test_non_project_question_gets_the_classifier_answer(monkeypatch, tmp_path, db):
    llm = FakeLLM({"ClassificationOutput": [_classified("NON_PROJECT", answer="<p>Hi!</p>")]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    assert bot.execute_workflow("c1", "hello", "7", 1, "") == "<p>Hi!</p>"


def test_steps_are_traced(monkeypatch, tmp_path, db):
    from modules.services.trace_store import default_store
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema("planz_tasks")],
                   "QueryResponse": [_query("SELECT title FROM planz_tasks"), _query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    bot.execute_workflow("conv-sql", "Show tasks", "7", 1, "")
    traces = [t for t in default_store().list(workflow="chat") if t["subject_id"] == "conv-sql"]
    steps = sorted(t["step"] for t in traces)
    # pick_tool is recorded as an error here (the fake model has no ToolChoice answer) and falls back.
    assert steps == ["answer", "classify", "execute_query", "execute_query", "generate_query", "generate_query",
                     "pick_tool"]
    first = min((t for t in traces if t["step"] == "execute_query"), key=lambda t: t["id"])
    assert {c["name"]: c["passed"] for c in first["checks"]}["no_project_filter"] is False


# ---------- zero rows on a named value ----------

hints = import_graph_module("modules.services.graphs.event_database.value_hints")


@pytest.mark.parametrize("sql,expected", [
    ("SELECT t.title FROM planz_tasks t JOIN planz_users u ON u.id = t.assigned_to "
     "WHERE u.first_name = 'Lan' AND t.project_id = 7", [("planz_users", "first_name", "Lan")]),
    ("SELECT title FROM planz_tasks WHERE project_id = 7 AND assigned_to = "
     "(SELECT id FROM planz_users WHERE first_name = 'Lan' AND last_name = 'Nguyen')",
     [("planz_users", "first_name", "Lan"), ("planz_users", "last_name", "Nguyen")]),
    ("SELECT title FROM planz_budgets WHERE project_id = 7 AND title LIKE '%catring%'",
     [("planz_budgets", "title", "catring")]),
    ("SELECT title FROM planz_tasks WHERE project_id = 7 AND status_id = 1", []),
    ("SELECT t.title FROM planz_tasks t JOIN planz_budgets b ON b.id = t.budget_id WHERE title = 'x' "
     "AND t.project_id = 7", []),  # unqualified and two tables: unknown owner, skipped
    ("not sql at all", []),
])
def test_named_values(sql, expected):
    assert [(v["table"], v["column"], v["value"]) for v in hints.named_values(sql)] == expected


def test_suggestions_only_for_values_that_do_not_exist():
    named = [{"table": "planz_users", "column": "first_name", "value": "Lan"},
             {"table": "planz_users", "column": "last_name", "value": "NGUYEN"},
             {"table": "planz_budgets", "column": "title", "value": "Fireworks"}]
    values = {("planz_users", "first_name"): ["Lan Anh", "Minh", "James"],
              ("planz_users", "last_name"): ["Nguyen", "Tran"],
              ("planz_budgets", "title"): ["Venue", "Catering"]}
    found = hints.suggest(named, lambda table, column: values[(table, column)])
    assert [(h["value"], h["closest"]) for h in found] == [("Lan", ["Lan Anh"])]
    assert hints.suggest(named, lambda t, c: (_ for _ in ()).throw(RuntimeError("db down"))) == []


@pytest.fixture
def planz(tmp_path):
    from fake_planz import make_fake_db
    return make_fake_db(tmp_path / "planz.sqlite")


LAN = ("SELECT title FROM planz_tasks WHERE project_id = 7 AND deleted = 0 AND assigned_to = "
       "(SELECT id FROM planz_users WHERE first_name = '{}')")


def test_zero_rows_on_a_name_asks_the_model_to_use_the_real_name(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema("planz_users")],
                   "QueryResponse": [_query(LAN.format("Lan")), _query(LAN.format("Lan Anh"))]})
    bot = _bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    fix_prompt = [p for kind, p in llm.calls if kind == "QueryResponse"][1]
    assert "value_not_found" in fix_prompt and "Lan Anh" in fix_prompt
    assert [r["title"] for r in out["rows"]] == ["Book venue"] and "Lan Anh" in out["query"]
    assert out["answer"] == "<p>ok</p>"


def test_names_from_other_projects_are_never_suggested(monkeypatch, tmp_path, planz):
    # Hoa works only on project 8; 'Hoaa' is a typo of her name, so only an unscoped lookup would offer it.
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(LAN.format("Hoaa"))]})
    bot = _bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "Show the tasks of Hoaa", 7, 5, "")
    assert out["rows"] == [] and len([1 for kind, _ in llm.calls if kind == "QueryResponse"]) == 1


def test_the_lookup_runs_once_per_question(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema("planz_users")],
                   "QueryResponse": [_query(LAN.format("Lan")), _query(LAN.format("Lan A"))]})
    bot = _bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    assert out["rows"] == [] and len([1 for kind, _ in llm.calls if kind == "QueryResponse"]) == 2


def test_lookup_check_is_traced(monkeypatch, tmp_path, planz):
    from modules.services.trace_store import default_store
    llm = FakeLLM({"ClassificationOutput": [_classified()], "SchemaRelevance": [_schema("planz_users")],
                   "QueryResponse": [_query(LAN.format("Lan")), _query(LAN.format("Lan Anh"))]})
    _bot(monkeypatch, tmp_path, planz, llm).answer_with_details("conv-hint", "Show the tasks of Lan", 7, 5, "")
    runs = sorted((t for t in default_store().list(workflow="chat")
                   if t["subject_id"] == "conv-hint" and t["step"] == "execute_query"), key=lambda t: t["id"])
    checks = [{c["name"]: c["passed"] for c in t["checks"]} for t in runs]
    assert checks[0]["named_values_found"] is False and checks[1]["named_values_found"] is True


def test_real_example_selector_gets_a_text_project_id(monkeypatch, tmp_path, db):
    """The project id is an int after validation; the few-shot selector joins its inputs as text.
    Every other graph test stubs the selector, which hid this crash."""
    import modules.services.common as common
    from langchain_community.vectorstores import FAISS
    from langchain_core.embeddings import DeterministicFakeEmbedding
    real = common.create_example_selector
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, db, llm)
    bot.example_selector = real(examples_mod.sql_examples, lambda: DeterministicFakeEmbedding(size=16), FAISS, 3,
                                ["input", "project_id"])
    out = bot.answer_with_details("c1", "Show all tasks", "7", 1, "https://app.example/")
    assert out["answer"] == "<p>ok</p>" and out["rows"]
    prompt = next(p for kind, p in llm.calls if kind == "QueryResponse")
    assert "SQL query:" in prompt  # examples were selected and shown


# ---------- tools first ----------

def _tool(**kw):
    return import_graph_module("modules.services.graphs.event_database.chat_tools").ToolChoice(**kw)


def test_a_tool_answers_without_writing_sql(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "ToolChoice": [_tool(tool="list_tasks", person="Lan")]})
    out = _bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    assert out["tool"] == "list_tasks" and sorted(r["title"] for r in out["rows"]) == ["Book venue", "Plan music"]
    assert not any(kind == "QueryResponse" for kind, _ in llm.calls)
    answer_prompt = next(p for kind, p in llm.calls if kind == "text")
    assert "Lan Anh Nguyen" in answer_prompt  # the answer says whose tasks these are


def test_no_fitting_tool_falls_back_to_text_to_sql(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "ToolChoice": [_tool(tool="none")],
                   "QueryResponse": [_query(GOOD)]})
    out = _bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "Odd question", 7, 5, "")
    assert out["tool"] is None and out["rows"] and any(kind == "QueryResponse" for kind, _ in llm.calls)


def test_tools_can_be_turned_off_for_comparison(monkeypatch, tmp_path, planz):
    monkeypatch.setenv("PLANZ_CHAT_TOOLS", "off")
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]})
    out = _bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "Show tasks", 7, 5, "")
    assert out["tool"] is None and not any(kind == "ToolChoice" for kind, _ in llm.calls)


def test_a_failing_tool_falls_back(monkeypatch, tmp_path, planz):
    tools_mod = import_graph_module("modules.services.graphs.event_database.chat_tools")
    monkeypatch.setattr(tools_mod, "run_tool", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    llm = FakeLLM({"ClassificationOutput": [_classified()], "ToolChoice": [_tool(tool="task_counts")],
                   "QueryResponse": [_query(GOOD)]})
    out = _bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "How many tasks?", 7, 5, "")
    assert out["tool"] is None and out["rows"]


def test_an_unknown_name_falls_back_to_text_to_sql(monkeypatch, tmp_path, planz):
    """'hoa' (flowers) is no category; text-to-SQL can still find the Flowers expense, a fixed query cannot."""
    llm = FakeLLM({"ClassificationOutput": [_classified()],
                   "ToolChoice": [_tool(tool="expenses", category="hoa")], "QueryResponse": [_query(GOOD)]})
    out = _bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "Minh da tra bao nhieu cho hoa?", 7, 5, "")
    assert out["tool"] is None and any(kind == "QueryResponse" for kind, _ in llm.calls)


# ---------- query builder ----------

def _spec(**kw):
    return import_graph_module("modules.services.graphs.event_database.query_builder").QuerySpec(**kw)


def test_the_builder_answers_without_writing_sql(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QuerySpec": [_spec(subject="tasks", person="Lan")]})
    out = _bot(monkeypatch, tmp_path, planz, llm, builder=True).answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    assert out["tool"] == "builder:tasks" and sorted(r["title"] for r in out["rows"]) == ["Book venue", "Plan music"]
    assert not any(kind == "QueryResponse" for kind, _ in llm.calls)
    spec_prompt = next(p for kind, p in llm.calls if kind == "QuerySpec")
    assert "Lan Anh Nguyen" in spec_prompt and "Today is 2026-12-03" in spec_prompt  # project values and DB date


def test_the_builder_hands_unsupported_questions_to_text_to_sql(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)],
                   "QuerySpec": [_spec(subject="expenses", unsupported="compare two months")]})
    out = _bot(monkeypatch, tmp_path, planz, llm, builder=True).answer_with_details("c1", "Oct vs Nov?", 7, 5, "")
    assert out["tool"] is None and any(kind == "QueryResponse" for kind, _ in llm.calls)


def test_a_failing_builder_falls_back_to_text_to_sql(monkeypatch, tmp_path, db):
    """The small test DB has no collaborators column: the builder fails and text-to-SQL answers."""
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)],
                   "QuerySpec": [_spec(subject="tasks")]})
    out = _bot(monkeypatch, tmp_path, db, llm, builder=True).answer_with_details("c1", "Show tasks", 7, 5, "")
    assert out["tool"] is None and out["rows"]


# ---------- action flow ----------

def _action(**kw):
    return import_graph_module("modules.services.graphs.event_database.chat_action").ChatAction(**kw)


def _whose(scope, words="", part="any"):
    return import_graph_module("modules.services.graphs.event_database.chat_action").WhoseRows(
        words=words, scope=scope, part=part)


def _act_bot(monkeypatch, tmp_path, planz, llm):
    return _bot(monkeypatch, tmp_path, planz, llm, builder=True, flow="action")


def test_action_query_answers_and_saves_state(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Show the tasks of Lan",
                                          spec=_spec(subject="tasks", person="Lan"))]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    assert out["tool"] == "builder:tasks" and sorted(r["title"] for r in out["rows"]) == ["Book venue", "Plan music"]
    kinds = [k for k, _ in llm.calls]
    assert kinds == ["ChatAction", "text"]  # one decision, one answer: no rewrite, no classifier
    state = bot.memory.last_state("c1")
    assert state["spec"] == {"subject": "tasks", "person": "Lan"} and "Book venue" in state["shown"]


def test_follow_up_sees_the_previous_spec_and_items(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Show the tasks of Lan",
                                          spec=_spec(subject="tasks", person="Lan")),
                                  _action(action="query", question="Show the late tasks of Lan",
                                          spec=_spec(subject="tasks", person="Lan", status="late"))]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    bot.answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    out = bot.answer_with_details("c1", "only the late ones", 7, 5, "")
    second = [p for k, p in llm.calls if k == "ChatAction"][1]
    assert '"person": "Lan"' in second and "Book venue" in second  # previous spec and items are in view
    assert [r["title"] for r in out["rows"]] == ["Book venue"]


def test_reply_needs_no_data_and_no_answer_call(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="reply", question="cam on", reply="Không có gì ạ!")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "cam on nhe", 7, 5, "")
    assert out["answer"] == "<p>Không có gì ạ!</p>" and [k for k, _ in llm.calls] == ["ChatAction"]


def test_empty_result_gets_one_revision(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="query", question="q", spec=_spec(subject="tasks", status="done", person="Lan")),
                                  _action(action="query", question="q", spec=_spec(subject="tasks", person="Lan"))]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "Lan co viec gi?", 7, 5, "")
    calls = [p for k, p in llm.calls if k == "ChatAction"]
    assert len(calls) == 2 and "returned no rows" in calls[1]
    assert sorted(r["title"] for r in out["rows"]) == ["Book venue", "Plan music"]


def test_a_named_task_drops_filters_nobody_asked_for(monkeypatch, tmp_path, planz):
    """'Plan music' with an added status=done finds nothing; the title alone finds it without a second model call."""
    llm = FakeLLM({"ChatAction": [_action(action="query", question="q",
                                          spec=_spec(subject="tasks", text="Plan music", status="done"))]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "plan music luc may h?", 7, 5, "")
    assert [k for k, _ in llm.calls].count("ChatAction") == 1
    assert [r["title"] for r in out["rows"]] == ["Plan music"]


def test_sql_action_goes_to_text_to_sql_with_the_stand_alone_question(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="sql", question="Compare October and November spending",
                                          topic="budget")], "QueryResponse": [_query(GOOD)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "thang 10 vs 11?", 7, 5, "")
    assert out["rows"] and out["tool"] is None
    sql_prompt = next(p for k, p in llm.calls if k == "QueryResponse")
    assert "Compare October and November spending" in sql_prompt


def test_answer_language_is_decided_in_code(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Việc của Lan",
                                          spec=_spec(subject="tasks", person="Lan"))]})
    _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "viec cua Lan con gi", 7, 5, "")
    answer_prompt = next(p for k, p in llm.calls if k == "text")
    assert "Vietnamese with full diacritics" in answer_prompt


def test_a_failing_action_step_falls_back_to_the_legacy_flow(monkeypatch, tmp_path, planz):
    """No ChatAction answer scripted: the action call raises, and the older flow still answers."""
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QuerySpec": [_spec(subject="tasks", person="Lan")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    assert out["tool"] == "builder:tasks" and out["rows"]
    assert [k for k, _ in llm.calls][:2] == ["ChatAction", "ClassificationOutput"]


@pytest.mark.parametrize("raw,expected", [
    ("SELECT 1 FROM t", "SELECT 1 FROM t"),
    ("```sql\nSELECT a FROM t WHERE project_id = 7\n```", "SELECT a FROM t WHERE project_id = 7"),
    ("I will sum the deposits. SELECT SUM(amount) FROM planz_expenses WHERE project_id = 7",
     "SELECT SUM(amount) FROM planz_expenses WHERE project_id = 7"),
    ("The query calculates the percentage of done tasks.", "The query calculates the percentage of done tasks."),
])
def test_sql_is_taken_out_of_prose(raw, expected):
    assert import_graph_module("modules.services.graphs.event_database.event_sql").sql_only(raw) == expected


def test_sql_prompt_carries_the_calendar(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="sql", question="Spending in November", topic="budget")],
                   "QueryResponse": [_query(GOOD)]})
    _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "thang 11 chi bao nhieu", 7, 5, "")
    sql_prompt = next(p for k, p in llm.calls if k == "QueryResponse")
    assert "Calendar: today is" in sql_prompt


def _nguyen_bot(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Tasks of Lan Anh Nguyen",
                                          spec=_spec(subject="tasks", person="Lan Anh Nguyen"))]})
    return llm, _act_bot(monkeypatch, tmp_path, planz, llm)


def test_a_shared_name_with_a_short_answer_is_answered_for_each_person(monkeypatch, tmp_path, planz):
    """Two people are named Nguyen and the model picked one: code cuts the spec back to the name the user said.
    Their tasks together are few, so the reply answers for each of them instead of asking which one."""
    llm, bot = _nguyen_bot(monkeypatch, tmp_path, planz)
    out = bot.answer_with_details("c1", "Nguyen lam gi roi", 7, 5, "")
    answer_prompt = next(p for k, p in llm.calls if k == "text")
    assert {r["for_person"] for r in out["rows"]} == {"James Nguyen", "Lan Anh Nguyen"}
    assert "already answer for each of them" in answer_prompt and out["trace"]["namesakes"] == "each"


def test_a_shared_name_with_a_long_answer_asks_which_one_with_sizes(monkeypatch, tmp_path, planz):
    llm, bot = _nguyen_bot(monkeypatch, tmp_path, planz)
    monkeypatch.setattr(import_graph_module("modules.services.graphs.event_database.checks"), "ASSUME_MAX_ROWS", 1)
    out = bot.answer_with_details("c1", "Nguyen lam gi roi", 7, 5, "")
    answer_prompt = next(p for k, p in llm.calls if k == "text")
    assert out["rows"] == [] and out["trace"]["namesakes"] == "ask"
    assert "could be" in answer_prompt and "James Nguyen (" in answer_prompt and "rows)" in answer_prompt


def test_a_follow_up_that_names_nothing_is_answered_with_its_reading(monkeypatch, tmp_path, planz):
    """The model asks back on "con gi nua khong" after a question about Lan: code says it continues that turn,
    the model answers, and the reply opens with the reading it was given for."""
    lan = _spec(subject="tasks", person="Lan")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Show the tasks of Lan", spec=lan),
                                  _action(action="clarify", question="con gi nua khong", reply="Which one?"),
                                  _action(action="query", question="C\u00e1c vi\u1ec7c c\u00f2n l\u1ea1i c\u1ee7a Lan", spec=lan)]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    bot.answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    out = bot.answer_with_details("c1", "c\u00f2n g\u00ec n\u1eefa kh\u00f4ng", 7, 5, "")
    assert out["trace"]["action"] == "clarify" and out["trace"]["final_action"] == "query"
    assert out["answer"].startswith("<p><em>M\u00ecnh hi\u1ec3u c\u00e2u n\u00e0y l\u00e0: C\u00e1c vi\u1ec7c c\u00f2n l\u1ea1i c\u1ee7a Lan.</em></p>")
    assert "follow-up" in next(p for k, p in reversed(llm.calls) if k == "ChatAction")


def test_a_first_message_that_names_nothing_is_still_asked_back(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="clarify", question="con gi nua khong", reply="Which one?")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "con gi nua khong", 7, 5, "")
    assert out["trace"]["final_action"] == "clarify" and "Which one?" in out["answer"]
    assert [k for k, _ in llm.calls] == ["ChatAction"]  # no second decision: nothing to continue


def test_sql_that_keeps_only_the_asker_is_asked_again(monkeypatch, tmp_path, planz):
    mine = "SELECT title FROM planz_tasks WHERE project_id = 7 AND deleted = 0 AND assigned_to = 5"
    # "giup a" only asks a favour: the small question says the message is not about the asker's rows
    llm = FakeLLM({"ChatAction": [_action(action="sql", question="Count Khang Pham's unfinished tasks", topic="tasks",
                                          spec=_spec(subject="tasks", person="me"))],
                   "WhoseRows": [_whose("not_own")], "QueryResponse": [_query(mine), _query(GOOD)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "dem giup a so viec chua xong", 7, 5, "")
    prompts = [p for k, p in llm.calls if k == "QueryResponse"]
    assert len(prompts) == 2 and "do not filter to them" in prompts[1] and "assigned_to" not in out["query"]


def test_sql_for_the_asker_is_kept_when_they_asked(monkeypatch, tmp_path, planz):
    mine = "SELECT title FROM planz_tasks WHERE project_id = 7 AND deleted = 0 AND assigned_to = 5"
    """The small question says the message asks for the asker's own rows."""
    llm = FakeLLM({"ChatAction": [_action(action="sql", question="Count my unfinished tasks", topic="tasks",
                                          spec=_spec(subject="tasks", person="me"))],
                   "WhoseRows": [_whose("own")], "QueryResponse": [_query(mine)]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "dem viec cua a chua xong", 7, 5, "")
    assert [k for k, _ in llm.calls].count("QueryResponse") == 1 and "assigned_to = 5" in out["query"]
    assert bot.memory.last_state("c1")["asked_self"] is True


# ---------- lookup: a question about one item is searched, read and answered from that item

def _read(**kw):
    return import_graph_module("modules.services.graphs.event_database.chat_action").LookupAnswer(**kw)


def test_lookup_answers_from_the_item_it_names(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="What does the Book venue task say?",
                                          find="book venue")],
                   "LookupAnswer": [_read(used=[1], found=True, answer="<p>Book venue: call three restaurants.</p>")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "what do we have to do for book venue", 7, 5, "L/")
    assert out["answer"] == "<p>Book venue: call three restaurants.</p>" and out["tool"] == "lookup"
    assert [r["title"] for r in out["rows"]] == ["Book venue"] and out["trace"]["path"] == "lookup"
    assert out["trace"]["lookup"]["candidates"][0] == "Book venue" and out["trace"]["lookup"]["found"] is True
    assert [k for k, _ in llm.calls] == ["ChatAction", "LookupAnswer"]   # one decision, one reading step
    reading = llm.calls[-1][1]
    assert "Call three restaurants" in reading and "L/1" in reading      # the notes and the link are given
    state = bot.memory.last_state("c1")
    assert state["action"] == "lookup" and state["shown"] == ["Book venue"] and state["spec"] is None


def test_lookup_names_the_other_items_the_words_fit(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="Who helps with the venue task?", find="venue task")],
                   "LookupAnswer": [_read(used=[1], others=[2, 1, 99], answer="<p>Nobody helps with it.</p>")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "who helps with the venue thing", 7, 5, "")
    seen = out["trace"]["lookup"]
    assert len(seen["others"]) == 1 and seen["others"][0] not in seen["used"]   # the used one and a bad number are left out
    assert out["answer"].startswith("<p>Nobody helps with it.</p>")
    assert f'If you meant "{seen["others"][0]}", tell me' in html.unescape(out["answer"])


def test_lookup_follow_up_searches_the_item_shown_before(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="When is Plan music due?", find="plan music"),
                                  _action(action="lookup", question="Who does Plan music?", find="")],
                   "LookupAnswer": [_read(used=[1], answer="<p>Plan music is due 01/05/2099.</p>"),
                                    _read(used=[1], answer="<p>James Nguyen.</p>")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    bot.answer_with_details("c1", "when is plan music due", 7, 5, "")
    out = bot.answer_with_details("c1", "who is on it", 7, 5, "")
    assert out["trace"]["lookup"]["candidates"] == ["Plan music"] and out["answer"] == "<p>James Nguyen.</p>"


def test_lookup_not_recorded_is_said_and_keeps_the_earlier_items(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="What time does the venue open?", find="venue")],
                   "LookupAnswer": [_read(used=[], found=False, answer="The opening time is not recorded.")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "what time does the venue open", 7, 5, "")
    assert out["answer"] == "<p>The opening time is not recorded.</p>" and out["rows"] == []
    assert out["trace"]["lookup"]["found"] is False and out["trace"]["path"] == "lookup"


def test_lookup_with_nothing_found_falls_back_to_text_to_sql(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="Is the xylophone tuned?", find="xylophone")],
                   "QueryResponse": [_query(GOOD)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "is the xylophone tuned", 7, 5, "")
    assert out["trace"]["path"] == "sql" and out["trace"]["lookup"]["problem"] == "no candidate"
    assert not any(k == "LookupAnswer" for k, _ in llm.calls)


def test_lookup_reading_step_failure_falls_back_to_text_to_sql(monkeypatch, tmp_path, planz):
    """No LookupAnswer scripted: the reading call raises, and the turn is still answered."""
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="When is Book venue due?", find="book venue")],
                   "QueryResponse": [_query(GOOD)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "when is book venue due", 7, 5, "")
    assert out["trace"]["path"] == "sql" and out["trace"]["lookup"]["problem"].startswith("answer:")
    assert out["answer"]


def test_me_filter_the_message_does_not_ask_for_is_dropped(monkeypatch, tmp_path, planz):
    me = _spec(subject="tasks", person="me")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks", spec=me)],
                   "WhoseRows": [_whose("not_own")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "which tasks are still open", 7, 5, "")
    assert out["trace"]["self"] == "dropped" and out["trace"]["spec"] == {"subject": "tasks"}
    assert out["trace"]["spec_model"]["person"] == "me"          # what the model wrote stays visible
    kinds = [k for k, _ in llm.calls]
    assert kinds.count("ChatAction") == 1 and kinds.count("WhoseRows") == 1   # one small call, no second look
    asked = next(p for k, p in llm.calls if k == "WhoseRows")
    assert "which tasks are still open" in asked and "Previous message of the user: (none)" in asked
    assert bot.memory.last_state("c1")["asked_self"] is False


def test_me_filter_is_kept_when_the_message_asks_for_own_rows(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="query", question="My tasks", spec=_spec(subject="tasks", person="me"))],
                   "WhoseRows": [_whose("own")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "show my tasks please", 7, 5, "")
    assert out["trace"]["self"] == "own" and out["trace"]["spec"]["person"] == "me"
    assert bot.memory.last_state("c1")["asked_self"] is True


def test_me_filter_is_continued_only_after_a_turn_about_own_rows(monkeypatch, tmp_path, planz):
    mine, narrowed = _spec(subject="tasks", person="me"), _spec(subject="tasks", person="me", status="open")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="My tasks", spec=mine),
                                  _action(action="query", question="My open tasks", spec=narrowed)],
                   "WhoseRows": [_whose("own"), _whose("continues_previous")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    first = bot.answer_with_details("c2", "show my tasks", 7, 5, "")
    second = bot.answer_with_details("c2", "only the open ones", 7, 5, "")
    assert first["trace"]["self"] == "own" and second["trace"]["self"] == "continued"
    assert second["trace"]["spec"]["person"] == "me"
    # The small question reads the previous message as the user typed it.
    assert "Previous message of the user: show my tasks" in [p for k, p in llm.calls if k == "WhoseRows"][1]
    # The same narrowing after a turn about the whole team has nothing to continue.
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks", spec=narrowed)],
                   "WhoseRows": [_whose("continues_previous")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c3", "only the open ones", 7, 5, "")
    assert out["trace"]["self"] == "dropped" and "person" not in out["trace"]["spec"]


def test_the_small_question_sets_the_part_the_asker_plays(monkeypatch, tmp_path, planz):
    """The model wrote "assignee" for a plain "what am I on"; the small question says any part."""
    mine = _spec(subject="tasks", person="me", person_part="assignee")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="My tasks", spec=mine)],
                   "WhoseRows": [_whose("own", part="any")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "what am I on", 7, 5, "")
    assert out["trace"]["self"] == "own" and out["trace"]["spec"] == {"subject": "tasks", "person": "me"}
    assert out["trace"]["spec_model"]["person_part"] == "assignee"
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Tasks I help on",
                                          spec=_spec(subject="tasks", person="me"))],
                   "WhoseRows": [_whose("own", part="collaborator")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c2", "tasks I help on", 7, 5, "")
    assert out["trace"]["spec"]["person_part"] == "collaborator"


def test_me_filter_the_spec_left_out_is_added_when_the_message_asks_for_own_rows(monkeypatch, tmp_path, planz):
    plain = _spec(subject="tasks", status="open")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks", spec=plain)],
                   "WhoseRows": [_whose("own")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "check the open tasks on my side", 7, 5, "")
    assert out["trace"]["self"] == "added" and out["trace"]["spec"]["person"] == "me"
    assert "person" not in out["trace"]["spec_model"] and bot.memory.last_state("c1")["asked_self"] is True
    # A first-person word that only asks a favour adds nothing.
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks", spec=plain)],
                   "WhoseRows": [_whose("not_own")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c2", "show me the open tasks", 7, 5, "")
    assert not out["trace"]["self"] and "person" not in out["trace"]["spec"]
    # No first-person word: the small question is not asked at all.
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks", spec=plain)]})
    _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c3", "which tasks are still open", 7, 5, "")
    assert "WhoseRows" not in [k for k, _ in llm.calls]


def test_a_spec_marked_unsupported_goes_to_text_to_sql_with_its_context(monkeypatch, tmp_path, planz):
    """The model chose query but wrote what the spec cannot do: code routes to SQL and passes the filters."""
    part = _spec(subject="tasks", status="open", unsupported="leave out the venue task")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks except the venue one", spec=part)],
                   "QueryResponse": [_query(GOOD)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details(
        "c1", "open tasks, not counting the venue", 7, 5, "")
    assert out["trace"]["path"] == "sql" and out["trace"]["routed"] == "query -> sql"
    asked = next(p for k, p in llm.calls if k == "QueryResponse")
    assert "The user's own words: open tasks, not counting the venue" in asked
    assert "cannot express and the SQL must do: leave out the venue task" in asked
    assert "(user id 5)" in asked and "Data rules of this database" in asked and "budget_id <> 0" in asked
    # "none" in the field is not a reason to leave the builder
    plain = _spec(subject="tasks", status="open", unsupported="None")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks", spec=plain)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c2", "which tasks are open", 7, 5, "")
    assert out["trace"]["path"] == "builder" and "routed" not in out["trace"]


def test_two_specs_are_run_and_compared_by_code(monkeypatch, tmp_path, planz):
    """ "done out of all": two specs through the builder, the arithmetic under computed_by_code, no SQL writer."""
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Share of open tasks",
                                          spec=_spec(subject="tasks", measure="count", status="open"),
                                          spec2=_spec(subject="tasks", measure="count"))]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "what share of tasks is open", 7, 5, "")
    two = out["trace"]["two"]
    assert out["trace"]["path"] == "builder" and two["second"]["value"] >= two["first"]["value"] > 0
    assert two["first_as_percent_of_second"] == round(100 * two["first"]["value"] / two["second"]["value"], 1)
    assert two["first"]["filters"]["status"] == "open" and not any(k == "QueryResponse" for k, _ in llm.calls)
    assert two["second_as_percent_of_first"] >= 100
    # the same spec twice is one spec
    same = _spec(subject="tasks", measure="count")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="All tasks", spec=same, spec2=same)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c3", "how many tasks", 7, 5, "")
    assert out["trace"]["path"] == "builder" and "two" not in out["trace"]
    # "X and I": the asker's filter stays even when the small question says the rows are not only theirs
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Tasks of An and me", spec=_spec(
                       subject="tasks", person="me", also_person="me"))],
                   "WhoseRows": [_whose("not_own")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c4", "tasks An and I are both on", 7, 5, "")
    assert out["trace"]["spec"]["person"] == "me" and out["trace"]["self"] == "own"
    # a second spec with no single figure: text-to-SQL answers, told about both sets of filters
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Open tasks against tasks per person",
                                          spec=_spec(subject="tasks", measure="count", status="open"),
                                          spec2=_spec(subject="tasks", measure="count", group_by="person"))],
                   "QueryResponse": [_query(GOOD)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c2", "open against per person", 7, 5, "")
    assert out["trace"]["path"] == "sql" and out["trace"]["two"] == "sql"
    assert "also needs a second figure or set" in next(p for k, p in llm.calls if k == "QueryResponse")


def test_sql_context_carries_the_previous_turn():
    ca = import_graph_module("modules.services.graphs.event_database.chat_action")
    text = ca.sql_context("and mine too?", {"question": "Overdue tasks of the venue milestone",
                                            "spec": {"subject": "tasks", "milestone": "Venue"}},
                          None, {5: "An Le", 6: "Binh Vo"}, 5, own="any")
    assert "Previous question in this chat: Overdue tasks of the venue milestone" in text
    assert '"milestone": "Venue"' in text and "assigned to or collaborate on" in text and "6 = Binh Vo" in text


def test_me_filter_stands_when_the_small_question_fails(monkeypatch, tmp_path, planz):
    """No WhoseRows answer scripted: the call raises, the model's filter is kept and the turn still answers."""
    llm = FakeLLM({"ChatAction": [_action(action="query", question="My tasks", spec=_spec(subject="tasks", person="me"))]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "show my tasks please", 7, 5, "")
    assert out["trace"]["self"] == "unchecked" and out["trace"]["spec"]["person"] == "me" and out["answer"]


def test_a_revision_that_writes_me_back_is_settled_without_a_second_small_call(monkeypatch, tmp_path, planz):
    """No task has these words, so the model is asked again and answers with the same "me" spec: the turn's
    memo takes the filter out again and the loop ends."""
    me = _spec(subject="tasks", person="me", text="fireworks permit")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Fireworks permit tasks", spec=me)],
                   "WhoseRows": [_whose("not_own")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "tasks about the fireworks permit", 7, 5, "")
    kinds = [k for k, _ in llm.calls]
    assert out["trace"]["revised"] is True and kinds.count("ChatAction") == 2 and kinds.count("WhoseRows") == 1
    assert "person" not in out["trace"]["spec"] and out["trace"]["self"] == "dropped"



def test_action_step_uses_the_reasoning_model_first_and_falls_back(monkeypatch, tmp_path, planz):
    spec = _spec(subject="tasks", person="Lan")
    plain = FakeLLM({"ChatAction": [_action(action="query", question="Tasks of Lan", spec=spec)]})
    thinking = FakeLLM({"ChatAction": [_action(action="query", question="Tasks of Lan (reasoned)", spec=spec)]})
    bot = _act_bot(monkeypatch, tmp_path, planz, plain)
    assert bot.act_llm is None                      # this model has no such mode: the usual model decides
    bot.act_llm = thinking
    bot.answer_with_details("c1", "Show the tasks of Lan", 7, 5, "")
    assert [k for k, _ in thinking.calls] == ["ChatAction"] and "ChatAction" not in [k for k, _ in plain.calls]

    class Broken:
        model_name = "broken"

        def with_structured_output(self, schema, **kw):
            raise RuntimeError("400 reasoning not supported")
    bot.act_llm = Broken()
    out = bot.answer_with_details("c2", "Show the tasks of Lan", 7, 5, "")
    assert [k for k, _ in plain.calls].count("ChatAction") == 1 and out["trace"]["path"] == "builder"


def test_not_stored_and_read_only_replies_are_written_by_code(monkeypatch, tmp_path, planz):
    """The model picks the kind; whatever it wrote in reply is not sent."""
    llm = FakeLLM({"ChatAction": [_action(action="reply", question="Hung's phone number", reply="It is 0901 234 567.",
                                          reply_kind="not_stored", about="Hung's mobile number")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "do we have Hung's mobile number?", 7, 5, "")
    assert out["trace"]["path"] == "reply" and out["trace"]["reply_kind"] == "not_stored"
    assert "0901" not in out["answer"] and "does not store" in out["answer"]
    llm = FakeLLM({"ChatAction": [_action(action="reply", question="Assign the slides task to Anna", reply="Done!",
                                          reply_kind="decline_write", about="assign the slides task to Anna")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c2", "please assign the slides task to Anna", 7, 5, "")
    assert "Done" not in out["answer"] and "only read" in out["answer"]
    assert [k for k, _ in llm.calls] == ["ChatAction"]            # no writing call


def test_small_talk_reply_is_still_the_models_text(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="reply", question="thanks", reply="You're welcome!")]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "thanks a lot", 7, 5, "")
    assert "You&#x27;re welcome!" in out["answer"] and "reply_kind" not in out["trace"]


def test_overview_is_computed_by_code_and_written_from_its_points(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="How is the event going?")]},
                  text=lambda prompt: "<p>written from the figures</p>")
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "how is the event going overall?", 7, 5, "")
    assert out["trace"]["path"] == "overview" and out["tool"] == "overview"
    assert out["answer"] == "<p>written from the figures</p>"
    written = [p for k, p in llm.calls if k == "text"]
    assert len(written) == 1 and "Figures:" in written[0] and '"tasks"' in written[0]   # the numbers came from code
    assert bot.memory.last_state("c1")["action"] == "overview"


def test_overview_sends_the_points_as_a_list_when_the_writing_call_fails(monkeypatch, tmp_path, planz):
    def broken(prompt):
        raise RuntimeError("timeout")
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="What needs attention?")]}, text=broken)
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    monkeypatch.setattr(bot_overview(), "attention_points",
                        lambda figures: [{"kind": "overdue_tasks", "fact": "2 open tasks are past the deadline.",
                                          "numbers": {"overdue": 2}, "rows": [{"title": "Book venue"}]}])
    out = bot.answer_with_details("c1", "what needs attention?", 7, 5, "")
    assert out["trace"]["path"] == "overview" and out["trace"]["overview"]["problem"].startswith("answer:")
    assert out["answer"] == "<ul><li>2 open tasks are past the deadline.</li></ul>"
    assert bot.memory.last_state("c1")["shown"] == ["Book venue"]


def test_overview_of_a_part_of_the_event_is_computed_from_that_part(monkeypatch, tmp_path, planz):
    part = _spec(subject="tasks", person="me", person_part="assignee")
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="What should I do first?", spec=part)],
                   "WhoseRows": [_whose("own")]}, text="<p>Start with the venue.</p>")
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "what should I handle first", 7, 5, "")
    assert out["trace"]["path"] == "overview" and out["trace"]["self"] == "own"
    assert out["trace"]["overview_scope"]["person"] == "the user asking"
    asked = llm.calls[-1][1]
    assert '"scope"' in asked and '"open_tasks"' in asked and '"budget"' not in asked   # the part's figures only
    state = bot.memory.last_state("c1")
    assert state["action"] == "overview" and state["spec"]["person"] == "me" and state["asked_self"] is True
    assert state["spec"]["status"] == "open"
    # A part the builder cannot place: the whole event's overview answers.
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="How is Zed doing?",
                                          spec=_spec(subject="tasks", person="Zed Nobody"))]}, text="<p>Fine.</p>")
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c2", "how is Zed doing", 7, 5, "")
    assert out["trace"]["path"] == "overview" and "overview_scope" not in out["trace"]


def bot_overview():
    return import_graph_module("modules.services.graphs.event_database.overview")


def test_action_prompt_lists_what_is_stored_and_what_the_chat_cannot_do(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="reply", question="hi", reply="Hello!")]})
    _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "hi", 7, 5, "")
    asked = next(p for k, p in llm.calls if k == "ChatAction")
    assert "Not stored (say so plainly" in asked and "The chat is read only" in asked and "- overview:" in asked


def test_empty_list_for_title_words_asks_whether_they_are_a_category():
    ca = import_graph_module("modules.services.graphs.event_database.chat_action")
    qb = import_graph_module("modules.services.graphs.event_database.query_builder")
    empty = {"rows": [], "note": None}
    line = ca.observation(qb.QuerySpec(subject="tasks", text="technical", status="overdue"), empty)
    assert "'technical'" in line and "category" in line and "milestone" in line
    assert ca.observation(qb.QuerySpec(subject="tasks", status="overdue"), empty) == "The spec ran and returned no rows."


def test_model_written_list_cut_by_the_row_cap_states_the_real_total(monkeypatch, tmp_path, db):
    bot = _bot(monkeypatch, tmp_path, db, FakeLLM({}))
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    monkeypatch.setattr(mod, "MAX_ROWS", 1)
    checked = guard.check_sql(GOOD, project_id=7, allowed_tables=bot.tables, max_rows=1)
    from types import SimpleNamespace
    query = SimpleNamespace(statement=checked["sql"], result=bot.database._execute(checked["sql"]))
    every = len(bot.database._execute(GOOD))
    assert len(query.result) == 1 < every
    state = {}
    bot._count_behind_limit(state, checked, query)
    assert state["tool_total"] == every and f"{every} rows match in all" in state["tool_note"]
    # the model's own LIMIT is what the user asked for ("top 2"): nothing is added
    own = guard.check_sql(GOOD + " LIMIT 1", project_id=7, allowed_tables=bot.tables, max_rows=1)
    state = {}
    bot._count_behind_limit(state, own, query)
    assert state == {}
    # a count that fails leaves the list and says it may be cut
    monkeypatch.setattr(bot.database, "_execute", lambda *a, **k: 1 / 0)
    state = {}
    bot._count_behind_limit(state, checked, query)
    assert "may not be complete" in state["tool_note"] and "tool_total" not in state
