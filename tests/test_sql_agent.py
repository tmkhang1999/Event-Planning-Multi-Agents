"""The chat SQL agent: the read-only guard, project scoping, conversation memory and the retry loop.

Written before the code (test-first). The database is a small SQLite file behind LangChain's SQLDatabase,
so no MySQL server or OpenAI key is needed.
"""
import html
import logging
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


def test_markup_from_stored_text_is_removed_before_the_answer_leaves(monkeypatch, tmp_path, planz, caplog):
    """A model that repeats a stored title with markup in it: the answer is cleaned at the one exit, and said so."""
    evil = '<p>Late: <img src=x onerror=alert(1)>Book venue <a href="javascript:alert(1)">open</a></p><script>x()</script>'
    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]}, text=lambda prompt: evil)
    bot = _bot(monkeypatch, tmp_path, planz, llm)
    with caplog.at_level(logging.WARNING):
        out = bot.answer_with_details("c1", "Show all tasks", 7, 1, "")
    assert out["answer"] == "<p>Late: Book venue <a>open</a></p>"
    assert out["markup_removed"] == {"<img>": 1, "link": 1, "<script>": 1}
    assert "markup removed" in caplog.text and "c1" in caplog.text
    assert bot.execute_workflow("c2", "Show all tasks", 7, 1, "") == "<p>Late: Book venue <a>open</a></p>"


def test_a_database_error_reaches_the_model_without_our_statement_or_the_database_name(monkeypatch, tmp_path,
                                                                                         planz, caplog):
    """The model gets the driver's message to fix its query; the statement that ran and the schema name stay here."""
    from sqlalchemy.exc import ProgrammingError
    event_sql = import_graph_module("modules.services.graphs.event_database.event_sql")

    class Driver(Exception):
        pass
    raised = ProgrammingError("SELECT secret_view FROM (SELECT * FROM planz_tasks WHERE project_id = 7) AS t", {},
                              Driver(1146, "Table 'planz_prod.planz_nope' doesn't exist"))

    class Db:
        class _engine:
            class url:
                database = "planz_prod"
    said = event_sql.db_error_for_model(raised, Db)
    assert said == """(1146, "Table 'planz_nope' doesn't exist")"""
    assert event_sql.db_error_for_model(ValueError("x " * 400)) == ("x " * 400).strip()[:300]

    llm = FakeLLM({"ClassificationOutput": [_classified()], "QueryResponse": [_query(GOOD)]})
    bot = _bot(monkeypatch, tmp_path, planz, llm)
    real, calls = planz._execute, []

    def fail_once(sql, *a, **k):
        own_query = str(sql).startswith("SELECT `title` FROM")
        if own_query:
            calls.append(sql)
            if len(calls) == 1:
                raise raised
        return real(sql, *a, **k)
    monkeypatch.setattr(planz, "_execute", fail_once)
    with caplog.at_level(logging.ERROR):
        out = bot.answer_with_details("c1", "Show all tasks", 7, 1, "")
    assert out["rows"] and len(calls) >= 2
    retry = [p for kind, p in llm.calls if kind == "QueryResponse"][-1]
    assert "planz_nope" in retry and "secret_view" not in retry and "[SQL:" not in retry
    assert "secret_view" in caplog.text  # the full error is still in the log for us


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
    """With options turned off the model words the question back, told the size behind each name."""
    monkeypatch.setenv("PLANZ_CHAT_OPTIONS", "0")
    llm, bot = _nguyen_bot(monkeypatch, tmp_path, planz)
    monkeypatch.setattr(import_graph_module("modules.services.graphs.event_database.checks"), "ASSUME_MAX_ROWS", 1)
    out = bot.answer_with_details("c1", "Nguyen lam gi roi", 7, 5, "")
    answer_prompt = next(p for k, p in llm.calls if k == "text")
    assert out["rows"] == [] and out["trace"]["namesakes"] == "ask" and out["options"] is None
    assert "could be" in answer_prompt and "James Nguyen (" in answer_prompt and "rows)" in answer_prompt
    with pytest.raises(_choices().Expired):   # a pick sent to a server that offers none
        bot.answer_with_details("c1", "", 7, 5, "", choice={"id": "ch_x", "key": "1"})


# ---------- options: the candidates come from the data, a pick is resolved by code ----------

def _choices():
    return import_graph_module("modules.services.graphs.event_database.choices")


def _asked_which_nguyen(monkeypatch, tmp_path, planz, draws=False):
    llm, bot = _nguyen_bot(monkeypatch, tmp_path, planz)
    monkeypatch.setattr(import_graph_module("modules.services.graphs.event_database.checks"), "ASSUME_MAX_ROWS", 1)
    return llm, bot, bot.answer_with_details("c1", "Nguyen lam gi roi", 7, 5, "", draws_options=draws)


def test_a_shared_name_is_asked_with_one_option_per_person(monkeypatch, tmp_path, planz):
    llm, bot, out = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    options = out["options"]
    assert options["mode"] == "required" and options["allow_text"] is True and "Nguyen" in options["question"]
    assert [(i["key"], i["label"], i["type"]) for i in options["items"]] == [
        ("1", "James Nguyen", "person"), ("2", "Lan Anh Nguyen", "person")]
    # The size behind each name, in the user's language (the message is Vietnamese).
    assert all(re.fullmatch(r"\d+ c\u00f4ng vi\u1ec7c", i["detail"]) for i in options["items"])
    assert all(set(i) == {"key", "label", "detail", "type"} for i in options["items"])  # what a pick does stays here
    assert [k for k, _ in llm.calls] == ["ChatAction"]            # code asked; the model wrote nothing
    assert out["trace"]["path"] == "options" and out["rows"] == []
    # A client that draws no buttons reads the same options as a numbered list.
    assert "<ol><li><strong>James Nguyen</strong>" in out["answer"]


def test_a_client_that_draws_buttons_gets_the_question_without_the_list(monkeypatch, tmp_path, planz):
    _, _, out = _asked_which_nguyen(monkeypatch, tmp_path, planz, draws=True)
    assert "<ol>" not in out["answer"] and out["answer"].startswith("<p>") and len(out["options"]["items"]) == 2


def test_a_pick_is_answered_from_that_persons_rows_without_a_decision_step(monkeypatch, tmp_path, planz):
    llm, bot, asked = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    llm.calls.clear()
    out = bot.answer_with_details("c1", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "1"})
    assert [k for k, _ in llm.calls] == ["text"]                  # only the answer is written by the model
    assert [r["title"] for r in out["rows"]] == ["Plan music"]    # James Nguyen's only task
    assert out["trace"]["path"] == "choice" and out["options"] is None
    assert out["picked"] == {"id": asked["options"]["id"], "key": "1"} and asked["picked"] is None
    state = bot.memory.last_state("c1")
    assert state["spec"]["person"] == "James Nguyen" and state["shown"] == ["Plan music"]
    assert bot.memory.get_conversation_history("c1")[-1]["user_message"] == "James Nguyen"   # the label, as if typed
    with pytest.raises(_choices().Expired):                       # the same button again: those options are closed
        bot.answer_with_details("c1", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "1"})


@pytest.mark.parametrize("typed", ["2", "2.", "#2", "lan anh nguyen", "Lan Anh Nguy\u1ec5n"])
def test_a_typed_number_or_label_picks_the_option(monkeypatch, tmp_path, planz, typed):
    llm, bot, _ = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    llm.calls.clear()
    out = bot.answer_with_details("c1", typed, 7, 5, "")
    assert out["trace"]["path"] == "choice" and [k for k, _ in llm.calls] == ["text"]
    assert out["picked"]["key"] == "2"                            # the client marks the button the words named
    assert bot.memory.last_state("c1")["spec"]["person"] == "Lan Anh Nguyen"


def test_other_text_while_options_are_open_is_a_normal_message_and_closes_them(monkeypatch, tmp_path, planz):
    llm, bot, asked = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    llm.calls.clear()
    out = bot.answer_with_details("c1", "the one who plans the music", 7, 5, "")
    assert "ChatAction" in [k for k, _ in llm.calls] and out["trace"].get("path") != "choice"
    with pytest.raises(_choices().Expired):
        bot.answer_with_details("c1", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "2"})


@pytest.mark.parametrize("choice", [{"id": "ch_wrong", "key": "1"}, {"id": None, "key": "1"}, {"id": "SAME", "key": "9"}])
def test_a_pick_that_is_not_open_is_refused_and_nothing_is_saved(monkeypatch, tmp_path, planz, choice):
    _, bot, asked = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    turns = len(bot.memory.get_conversation_history("c1"))
    sent = {**choice, "id": asked["options"]["id"] if choice["id"] == "SAME" else choice["id"]}
    with pytest.raises(_choices().Expired):
        bot.answer_with_details("c1", "", 7, 5, "", choice=sent)
    assert len(bot.memory.get_conversation_history("c1")) == turns
    # Options are kept per conversation: another conversation cannot use this one's id.
    with pytest.raises(_choices().Expired):
        bot.answer_with_details("c2", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "1"})


def test_a_turn_that_saves_no_state_still_closes_the_options(monkeypatch, tmp_path, planz):
    """The older flow answers a turn without saving a state. The options of the turn before must not stay
    open behind it, or a later "1" would pick from a question the user has long left."""
    _, bot, asked = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    bot.memory.add_interaction("c1", "something else", "<p>ok</p>")
    assert bot.memory.open_options("c1") is None and bot.memory.last_state("c1").get("options")
    with pytest.raises(_choices().Expired):
        bot.answer_with_details("c1", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "1"})


def test_a_pick_that_cannot_be_applied_is_answered_as_its_label(monkeypatch, tmp_path, planz):
    """The person was removed between the question and the pick: the label goes through the chat as a typed
    reply, so the user still gets an answer and never an error."""
    llm, bot, asked = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    planz._execute("UPDATE planz_users SET last_name = 'Vo' WHERE id = 3")
    llm.calls.clear()
    out = bot.answer_with_details("c1", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "1"})
    assert "ChatAction" in [k for k, _ in llm.calls]
    assert "James Nguyen" in next(p for k, p in llm.calls if k == "ChatAction") and out["answer"]


def test_a_name_nothing_has_offers_the_ones_spelled_close(planz):
    qb, choices = import_graph_module("modules.services.graphs.event_database.query_builder"), _choices()
    values = qb.project_values(planz, 7)
    result = qb.run(_spec(subject="tasks", person="Jmaes"), planz, values, project_id=7, user_id=5, workspace_link="")
    assert result["open"] == {"field": "person", "said": "Jmaes", "how": "near", "candidates": ["James Nguyen"]}
    options = choices.for_open_name(_spec(subject="tasks", person="Jmaes"), result["open"], "Tasks of Jmaes", "en")
    assert options["mode"] == "suggested" and [i["label"] for i in options["items"]] == ["James Nguyen"]
    assert options["items"][0]["apply"]["spec"]["person"] == "James Nguyen"
    spent = qb.run(_spec(subject="expenses", category="Venu | Catering"), planz, values, project_id=7, user_id=5,
                   workspace_link="")
    assert spent["open"]["candidates"] == ["Venue"]
    pinned = choices.pinned(_spec(subject="expenses", category="Venu | Catering"), spent["open"], "Venue")
    assert pinned.category == "Venue | Catering"                  # only the open half is replaced
    # Nothing close: no option is better than a guess.
    far = qb.run(_spec(subject="tasks", person="Zoltan"), planz, values, project_id=7, user_id=5, workspace_link="")
    assert far["open"] is None and choices.for_open_name(_spec(subject="tasks"), far["open"], "q", "en") is None


def test_lookup_offers_the_other_items_and_a_pick_reads_that_item(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="lookup", question="Who helps with the venue task?", find="venue task")],
                   "LookupAnswer": [_read(used=[1], others=[2], answer="<p>Nobody helps with it.</p>"),
                                    _read(used=[1], answer="<p>Khang helps.</p>")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "who helps with the venue thing", 7, 5, "", draws_options=True)
    other = out["trace"]["lookup"]["others"][0]
    assert out["answer"] == "<p>Nobody helps with it.</p>"        # the sentence naming the other item is a button now
    assert out["options"]["mode"] == "suggested" and [i["label"] for i in out["options"]["items"]] == [other]
    assert out["options"]["items"][0]["type"] in _choices().TYPES
    llm.calls.clear()
    picked = bot.answer_with_details("c1", "", 7, 5, "", choice={"id": out["options"]["id"], "key": "1"})
    assert [k for k, _ in llm.calls] == ["LookupAnswer"]          # no search, no decision: that one item is read
    assert f"'title': '{other}'" in llm.calls[0][1] and "'n': 2" not in llm.calls[0][1]
    assert picked["answer"] == "<p>Khang helps.</p>" and bot.memory.last_state("c1")["shown"] == [other]


def test_a_question_back_from_the_model_gets_the_people_who_share_the_name(monkeypatch, tmp_path, planz):
    planz._execute("UPDATE planz_users SET first_name = 'Minh' WHERE id = 3")   # Minh Tran and Minh Nguyen
    llm = FakeLLM({"ChatAction": [_action(action="clarify", question="Minh", reply="Which Minh?"),
                                  _action(action="query", question="Tasks of Minh Nguyen",
                                          spec=_spec(subject="tasks", person="Minh Nguyen"))]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "viec cua Minh", 7, 5, "")
    assert out["trace"]["final_action"] == "clarify" and "Which Minh?" in out["answer"]
    assert out["options"]["mode"] == "suggested"
    assert sorted(i["label"] for i in out["options"]["items"]) == ["Minh Nguyen", "Minh Tran"]
    key = next(i["key"] for i in out["options"]["items"] if i["label"] == "Minh Nguyen")
    llm.calls.clear()
    bot.answer_with_details("c1", "", 7, 5, "", choice={"id": out["options"]["id"], "key": key})
    # The pick is sent on as the full name: the one reply that cannot be read two ways.
    assert "Minh Nguyen" in next(p for k, p in llm.calls if k == "ChatAction")
    assert bot.memory.get_conversation_history("c1")[-1]["user_message"] == "Minh Nguyen"


def test_a_question_back_that_names_people_in_full_offers_them(monkeypatch, tmp_path, planz):
    """A name that opens the sentence is not read as a name by grounding, so the model asks on its own. The
    people its question names in full are offered, and only those the event has."""
    planz._execute("UPDATE planz_users SET first_name = 'Minh' WHERE id = 3")   # Minh Tran and Minh Nguyen
    ask = _action(action="clarify", question="Minh", reply="Do you mean Minh Tran or Minh Nguyen?")
    llm = FakeLLM({"ChatAction": [ask, _action(action="clarify", question="Minh",
                                               reply="Do you mean Minh Tran or Minh Hoang?")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "Minh co bao nhieu viec?", 7, 5, "")
    assert out["trace"]["path"] == "clarify" and "Minh" not in out["trace"]["grounding"]
    assert out["options"]["mode"] == "suggested"
    assert [i["label"] for i in out["options"]["items"]] == ["Minh Tran", "Minh Nguyen"]   # in the order asked
    # One real person and one the model made up: nothing to pick between, so no buttons.
    assert bot.answer_with_details("c2", "Minh co bao nhieu viec?", 7, 5, "")["options"] is None


def test_a_pick_keeps_the_language_of_the_question(monkeypatch, tmp_path, planz):
    planz._execute("UPDATE planz_users SET first_name = 'Minh' WHERE id = 3")
    planz._execute("UPDATE planz_users SET last_name = 'Nguy\u1ec5n' WHERE id = 3")
    sql_agent = import_graph_module("modules.services.graphs.event_database.event_sql")
    assert sql_agent.detect_language("Minh Nguy\u1ec5n") == "vi"   # the label alone reads as Vietnamese
    llm = FakeLLM({"ChatAction": [_action(action="clarify", question="Minh", reply="Which Minh do you mean?"),
                                  _action(action="query", question="Tasks of Minh Nguy\u1ec5n",
                                          spec=_spec(subject="tasks", person="Minh Nguy\u1ec5n"))]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "How many tasks does Minh have?", 7, 5, "")
    key = next(i["key"] for i in out["options"]["items"] if i["label"] == "Minh Nguy\u1ec5n")
    bot.answer_with_details("c1", "", 7, 5, "", choice={"id": out["options"]["id"], "key": key})
    assert bot.memory.last_state("c1")["lang"] == "en"


def test_the_answer_to_a_pick_is_written_for_the_person_picked(monkeypatch, tmp_path, planz):
    """The model reworded "Nguyen" as the other candidate's full name; the picked name replaces it."""
    llm, bot, asked = _asked_which_nguyen(monkeypatch, tmp_path, planz)
    llm.calls.clear()
    bot.answer_with_details("c1", "", 7, 5, "", choice={"id": asked["options"]["id"], "key": "1"})
    assert bot.memory.last_state("c1")["question"] == "Tasks of James Nguyen"
    assert "Tasks of James Nguyen" in llm.calls[0][1] and "Tasks of Lan Anh Nguyen" not in llm.calls[0][1]


def test_options_say_who_was_picked_and_what_tells_two_names_apart():
    from types import SimpleNamespace as NS
    c = _choices()
    assert c.asked_about("How many tasks does minh have?", "Minh", "Minh Tran") == "How many tasks does Minh Tran have?"
    assert c.asked_about("Tasks of the lead", "Minh", "Minh Tran") == "Tasks of the lead (Minh Tran)"
    assert c.asked_about("Tasks of Minh Tran", "Minh", "Minh Tran") == "Tasks of Minh Tran"
    assert c.asked_about("Minhs tasks", "Minh", "Minh Tran") == "Minhs tasks (Minh Tran)"     # whole words only
    # The model's rewording named the other candidate in full: that name goes, not the one word inside it.
    assert c.asked_about("Tasks of Lan Anh Nguyen", "Nguyen", "James Nguyen",
                         ["James Nguyen", "Lan Anh Nguyen"]) == "Tasks of James Nguyen"
    people = [NS(name="Minh Tr\u1ea7n", role="Content lead"), NS(name="Minh V\u00f5", role=""), NS(name="An", role="")]
    found = c.for_named("B\u1ea1n h\u1ecfi Minh V\u00f5 hay minh tran? An c\u0169ng \u0111\u01b0\u1ee3c.", people, "vi")
    assert [(i["label"], i["detail"]) for i in found["items"]] == [("Minh V\u00f5", ""), ("Minh Tr\u1ea7n", "Content lead")]
    assert found["items"][0]["apply"] == {"kind": "say", "text": "Minh V\u00f5"}
    assert c.for_named("Minh Tr\u1ea7n?", people, "vi") is None and c.for_named("", people, "vi") is None
    assert c.for_named("Minh Tran or Minh Vo?", None, "en") is None
    spec = import_graph_module("modules.services.graphs.event_database.query_builder").QuerySpec(
        subject="tasks", person="Minh")
    opened = {"field": "person", "said": "Minh", "how": "several", "candidates": ["Minh Tr\u1ea7n", "Minh V\u00f5"]}
    made = c.for_open_name(spec, opened, "Tasks of Minh", "en", {"Minh Tr\u1ea7n": "Content lead"})
    assert [i["detail"] for i in made["items"]] == ["Content lead", ""]
    assert made["items"][0]["apply"]["question"] == "Tasks of Minh Tr\u1ea7n"
    assert c.people_details(None) == {} and c.people_details(NS(index=NS(people=people))) == {"Minh Tr\u1ea7n": "Content lead"}


def test_options_are_plain_data_built_by_rules():
    c = _choices()
    one = lambda label, detail="": c.item(label, {"kind": "say", "text": label}, detail, "person")  # noqa: E731
    assert c.make("required", "q", [one("A")]) is None                       # one candidate is not a question
    assert c.make("suggested", "q", [one("A")])["items"][0]["key"] == "1"
    assert c.make("required", "q", [one(str(n)) for n in range(7)]) is None  # too many to scan: asked in words
    assert len(c.make("suggested", "q", [one(str(n)) for n in range(9)])["items"]) == c.MAX_ITEMS
    same = c.make("required", "q", [one("Venue deposit", "2026-10-01"), one("Venue deposit", "2026-10-01"),
                                    one("Venue deposit", "2026-11-01")])
    assert [i["detail"] for i in same["items"]] == ["2026-10-01", "2026-11-01"]   # told apart by the detail line
    risky = c.make("required", "Which <b>one</b>?", [one("<img src=x onerror=alert(1)>"), one("B")])
    assert "<img" not in c.as_html(risky, with_list=True) and "&lt;img" in c.as_html(risky, with_list=True)
    assert "apply" not in str(c.public(risky)) and c.public(None) is None and c.public({"items": []}) is None
    assert c.typed(same, "3") is None and c.typed(same, "") is None and c.typed(None, "1") is None
    assert c.typed(same, "venue deposit") is None and c.typed(same, "2")["detail"] == "2026-11-01"  # a shared label names neither
    assert c.item("x", {}, kind="nonsense")["type"] == "reading" and len(c.item("y" * 500, {})["label"]) == c.MAX_LABEL_CHARS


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
    # Code asks which part of the event, with what the data shows for each part, and no model call.
    llm = FakeLLM({"ChatAction": [_action(action="clarify", question="con gi nua khong", reply="Which one?")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "con gi nua khong", 7, 5, "")
    assert out["trace"]["final_action"] == "clarify" and out["trace"]["path"] == "vague" and llm.calls == []
    items = [(it["label"], it["detail"]) for it in out["options"]["items"]]
    # The asker (Khang Pham) has one open task, overdue; 57m of 200m is spent; nothing is due in 7 days.
    assert items == [("T\u00ecnh h\u00ecnh chung c\u1ee7a s\u1ef1 ki\u1ec7n", "2/6 vi\u1ec7c \u0111\u00e3 xong, 2 vi\u1ec7c tr\u1ec5 h\u1ea1n"),
                     ("Vi\u1ec7c c\u1ee7a t\u00f4i", "1 vi\u1ec7c ch\u01b0a xong, 1 vi\u1ec7c tr\u1ec5 h\u1ea1n"),
                     ("Ng\u00e2n s\u00e1ch v\u00e0 chi ph\u00ed", "\u0111\u00e3 chi 28.5% ng\u00e2n s\u00e1ch")]
    assert out["options"]["mode"] == "required" and "<ol>" in out["answer"]   # no buttons: the list is in the text
    assert bot.memory.last_state("c1")["action"] == "clarify"
    # Typing "2" picks "my tasks": that question goes through the chat as if typed.
    llm.structured["ChatAction"] = [_action(action="query", question="My open tasks",
                                            spec=_spec(subject="tasks", person="me", status="open"))]
    llm.structured["WhoseRows"] = [_whose("own")]
    picked = bot.answer_with_details("c1", "2", 7, 5, "")
    assert picked["picked"]["key"] == "2" and picked["trace"]["path"] == "builder"
    asked = next(p for k, p in llm.calls if k == "ChatAction")
    assert "Vi\u1ec7c c\u1ee7a t\u00f4i c\u00f2n nh\u1eefng g\u00ec?" in asked


def test_vague_words_after_a_data_turn_or_a_greeting_are_not_asked_back_by_code(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="reply", question="hi", reply="Hello!")]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    assert bot.answer_with_details("c1", "hi", 7, 5, "")["trace"]["path"] == "reply"   # small talk stays small talk
    # After a turn about data, "con gi nua khong" continues it: the model decides, as before.
    llm.structured["ChatAction"] = [_action(action="query", question="Show the tasks of Lan",
                                            spec=_spec(subject="tasks", person="Lan"))]
    bot.answer_with_details("c2", "Show the tasks of Lan", 7, 5, "")
    out = bot.answer_with_details("c2", "con gi nua khong", 7, 5, "")
    assert out["trace"]["path"] != "vague" and out["trace"]["action"] == "query"


def test_a_follow_up_that_drops_the_part_is_kept_on_it_unless_it_says_whole(monkeypatch, tmp_path, planz):
    venue = _spec(subject="tasks", category="Venue", measure="count")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="How many tasks does Venue have?", spec=venue)]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    bot.answer_with_details("c1", "how many tasks does venue have", 7, 5, "")
    # The model dropped Venue: code keeps the part the conversation is on and offers the whole event.
    llm.structured["ChatAction"] = [_action(action="query", question="How many tasks are open?",
                                            spec=_spec(subject="tasks", measure="count", status="open"))]
    out = bot.answer_with_details("c1", "and how many are still open?", 7, 5, "")
    assert out["trace"]["scope_kept"] is True and out["trace"]["other_scope"] == "whole"
    assert out["trace"]["spec"]["category"] == "Venue"
    assert out["answer"].startswith("<p><em>I read this as: and how many are still open (only category Venue).</em></p>")
    assert out["options"]["items"][0]["label"] == "The whole event"
    # Said in words: the whole event stands.
    llm.structured["ChatAction"] = [_action(action="query", question="How many tasks does Venue have?", spec=venue)]
    bot.answer_with_details("c2", "how many tasks does venue have", 7, 5, "")
    llm.structured["ChatAction"] = [_action(action="query", question="How many tasks are open?",
                                            spec=_spec(subject="tasks", measure="count", status="open"))]
    out = bot.answer_with_details("c2", "and overall, how many are still open?", 7, 5, "")
    assert "scope_kept" not in out["trace"] and "category" not in out["trace"]["spec"]


def test_an_open_scope_follow_up_says_its_reading_and_offers_the_other(monkeypatch, tmp_path, planz):
    venue = _spec(subject="tasks", category="Venue", measure="count")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="How many tasks does Venue have?", spec=venue)]})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    bot.answer_with_details("c1", "how many tasks does venue have", 7, 5, "")
    # The follow-up names nothing: the model kept Venue, so the other reading is the whole event.
    open_venue = _spec(subject="tasks", category="Venue", measure="count", status="open")
    llm.structured["ChatAction"] = [_action(action="query", question="How many Venue tasks are still open?",
                                            spec=open_venue)]
    out = bot.answer_with_details("c1", "how many are still open?", 7, 5, "")
    assert out["trace"]["other_scope"] == "whole"
    assert out["answer"].startswith("<p><em>I read this as: How many Venue tasks are still open.</em></p>")
    assert out["answer"].endswith("<p>If you meant the whole event, tell me and I will check that instead.</p>")
    item = out["options"]["items"][0]
    assert out["options"]["mode"] == "suggested" and item["label"] == "The whole event" and item["detail"] == "4 tasks"
    # Picking it runs the same count without the category: 4 open tasks in the whole event.
    picked = bot.answer_with_details("c1", "", 7, 5, "", choice={"id": out["options"]["id"], "key": "1"})
    assert picked["trace"]["spec"] == {"subject": "tasks", "measure": "count", "status": "open"}
    # A follow-up that names its own part is not open: no reading line, no option.
    llm.structured["ChatAction"] = [_action(action="query", question="Open Catering tasks?",
                                            spec=_spec(subject="tasks", category="Catering", measure="count"))]
    out = bot.answer_with_details("c1", "and catering?", 7, 5, "")
    assert "other_scope" not in out["trace"] and not out.get("options")


def test_nothing_found_with_a_filter_carried_from_the_turn_before_is_not_said_as_a_fact(monkeypatch, tmp_path, planz):
    """"which are overdue?" after a turn about high-priority tasks: none of those is overdue, but two tasks are.
    The answer gives the two, says the reading it took and that the high-priority ones have none."""
    high = _spec(subject="tasks", priority="high")
    late_high = _spec(subject="tasks", priority="high", status="overdue")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Which tasks are high priority?", spec=high)]
                   + [_action(action="query", question="Which high-priority tasks are overdue?", spec=late_high)] * 3})
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    bot.answer_with_details("c1", "which tasks are high priority?", 7, 5, "")
    out = bot.answer_with_details("c1", "which are overdue?", 7, 5, "")
    assert out["trace"]["carried_dropped"] == {"priority": "high"}
    assert out["trace"]["spec"] == {"subject": "tasks", "status": "overdue"}
    assert sorted(r["title"] for r in out["rows"]) == ["Book venue", "Hire photographer"]
    assert out["answer"].startswith("<p><em>I read this as: which are overdue (not only high priority).</em></p>")
    assert out["answer"].endswith("<p>Counting only high priority, there are none.</p>")


def test_a_period_after_today_is_dropped_from_overdue_tasks(monkeypatch, tmp_path, planz):
    spec = _spec(subject="tasks", status="overdue", date_from="2099-01-01", date_to="2099-01-31")
    llm = FakeLLM({"ChatAction": [_action(action="query", question="Overdue tasks next week", spec=spec)]})
    out = _act_bot(monkeypatch, tmp_path, planz, llm).answer_with_details("c1", "anything late?", 7, 5, "")
    assert out["trace"]["period_dropped"] == ["2099-01-01", "2099-01-31"]
    assert sorted(r["title"] for r in out["rows"]) == ["Book venue", "Hire photographer"]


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
    assert out["answer"] == "<p>You're welcome!</p>" and "reply_kind" not in out["trace"]


def test_overview_is_computed_by_code_and_written_from_its_points(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="How is the event going?")]},
                  text=lambda prompt: "<p>written from the figures</p>")
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "how is the event going overall?", 7, 5, "")
    assert out["trace"]["path"] == "overview" and out["tool"] == "overview"
    # Code writes the base figures as the first line; the model's text follows and is told not to repeat them.
    first, rest = out["answer"].split("\n", 1)
    assert "136 days to its deadline (18/04/2027)" in first and "2 of 6 tasks done (33.3%), 4 open, 2 overdue" in first
    assert rest == "<p>written from the figures</p>"
    written = [p for k, p in llm.calls if k == "text"]
    assert len(written) == 1 and "Figures:" in written[0] and '"tasks"' in written[0]   # the numbers came from code
    assert '"shown_above"' in written[0]
    assert "verdict" not in out["trace"]["overview"]
    assert bot.memory.last_state("c1")["action"] == "overview"


def test_overview_sends_the_points_as_a_list_when_the_writing_call_fails(monkeypatch, tmp_path, planz):
    def broken(prompt):
        raise RuntimeError("timeout")
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="What needs attention?")]}, text=broken)
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    monkeypatch.setattr(bot_overview(), "attention_points",
                        lambda figures, focus=None: [{"kind": "overdue_tasks", "fact": "2 open tasks are past the deadline.",
                                                      "numbers": {"overdue": 2}, "rows": [{"title": "Book venue"}]}])
    out = bot.answer_with_details("c1", "what needs attention?", 7, 5, "")
    assert out["trace"]["path"] == "overview" and out["trace"]["overview"]["problem"].startswith("answer:")
    assert out["answer"].endswith("\n<ul><li>2 open tasks are past the deadline.</li></ul>")
    # The reading taken comes first ("what needs attention" does not say the whole event), then the status line.
    assert out["answer"].startswith("<p><em>I read this as: how the whole event is going.</em></p>\n<p>Dam cuoi")
    assert bot.memory.last_state("c1")["shown"] == ["Book venue"]


def test_overview_of_a_category_opens_with_its_progress_and_budget(monkeypatch, tmp_path, planz):
    # Venue has two tasks (Book venue open and overdue, Pay venue deposit done) and 30m spent of 100m.
    part = _spec(subject="tasks", category="Venue")
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="How is the venue part going?", spec=part)]},
                  text=lambda prompt: "<p>Book the venue first.</p>")
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "how is the venue part going", 7, 5, "")
    first = out["answer"].split("\n")[0]
    assert "Category Venue: 1 of 2 tasks done (50%), 1 open, 1 overdue." in first
    assert "Budget of Venue: 30,000,000 VND spent of 100,000,000 VND (30%), 70,000,000 VND left." in first
    assert out["answer"].endswith("<p>Book the venue first.</p>")
    asked = llm.calls[-1][1]
    assert '"progress"' in asked and '"part_budget"' in asked and '"shown_above"' in asked


def test_overview_of_a_milestone_gives_its_date_and_days_left(monkeypatch, tmp_path, planz):
    part = _spec(subject="tasks", milestone="Engagement")
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="Engagement on track?", spec=part)]},
                  text=lambda prompt: "<p>Two tasks left.</p>")
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "is the engagement milestone on track?", 7, 5, "")
    assert "Milestone Engagement: due 10/01/2027, in 38 days." in out["answer"].split("\n")[0]
    # "On track" asks for a forecast the data does not hold: code says so once, at the end.
    assert out["answer"].endswith("<p><em>These figures show where things stand today; they cannot say whether"
                                  " the event will be ready in time.</em></p>")
    assert out["trace"]["overview"]["verdict"] is True


def test_who_to_chase_is_ranked_by_code_and_put_first(monkeypatch, tmp_path, planz):
    llm = FakeLLM({"ChatAction": [_action(action="overview", question="Who should I chase first?")]},
                  text=lambda prompt: "<p>Chase Khang first.</p>")
    bot = _act_bot(monkeypatch, tmp_path, planz, llm)
    out = bot.answer_with_details("c1", "who should I chase first?", 7, 5, "")
    assert out["trace"]["overview"]["points"][0] == "chase"
    # Code writes the ranking under the status line, in its order, so the answer cannot reorder it.
    assert ("To chase first (open tasks overdue or due in the next 7 days): Khang Pham 1 (1 overdue, 0 due soon);"
            " Lan Anh Nguyen 1 (1 overdue, 0 due soon).") in out["answer"].split("\n")[1]
    points = llm.calls[-1][1].split("most urgent first; none listed means the data shows none):\n")[1]
    # One overdue task each: the tie is kept and ordered by name.
    assert points.startswith("- People with the most open tasks overdue or due in the next 7 days: Khang Pham 1"
                             " (1 overdue, 0 due soon, 1 open in all); Lan Anh Nguyen 1 (1 overdue")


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


# ---------- guard: the scope is enforced by the rewrite, not by how the query was written ----------

def _scoped_rows(planz, sql):
    r = check(sql)
    assert r["ok"], r["problems"]
    return [tuple(dict(x).values()) for x in planz._execute(r["run_sql"])]


# Each of these passed the project-filter check before the rewrite and read project 8 (or every user).
LEAKY = [
    "SELECT title FROM planz_tasks WHERE NOT project_id = 7",
    "SELECT title FROM planz_tasks WHERE (project_id = 7) = 0",
    "SELECT title, project_id = 7 AS mine FROM planz_tasks",
    "SELECT title FROM planz_tasks WHERE CASE WHEN project_id = 7 THEN 0 ELSE 1 END = 1",
    "SELECT title FROM planz_tasks WHERE project_id = 7 UNION SELECT title FROM planz_tasks",
    "SELECT t2.title FROM planz_tasks t JOIN planz_tasks t2 ON t2.id <> t.id WHERE t.project_id = 7",
    "SELECT t.title FROM planz_tasks t WHERE EXISTS (SELECT 1 FROM planz_projects p WHERE p.id = 7)",
    "SELECT title FROM planz_tasks WHERE project_id = 7 /*! OR 1 = 1 */",
    "SELECT title FROM planz_tasks WHERE project_id = 7 /*!50000 UNION SELECT title FROM planz_tasks */",
    "SELECT p2.title FROM planz_projects p JOIN planz_projects p2 ON p2.id <> p.id WHERE p.id = 7",
]


@pytest.mark.parametrize("sql", LEAKY)
def test_no_way_of_writing_the_query_reads_another_project(planz, sql):
    text = str(_scoped_rows(planz, sql))
    assert "Other project task" not in text and "Secret task" not in text and "year-end" not in text


def test_people_roles_and_settings_are_limited_to_this_project(planz):
    """Tables without a project_id: only people on this project's tasks, their roles, display settings."""
    names = {r[0] for r in _scoped_rows(planz, "SELECT u.first_name FROM planz_users u, planz_projects p WHERE p.id = 7")}
    assert names == {"Lan Anh", "Minh", "James", "Khang"}   # Hoa is on project 8 only
    holders = {r[0] for r in _scoped_rows(
        planz, "SELECT rp.user_id FROM planz_roles_in_project rp, planz_projects p WHERE p.id = 7")}
    assert holders == {1, 5}                                 # user 4 holds a role, but is not on this project
    planz._execute("INSERT INTO planz_settings VALUES ('smtp_password', 'hunter2')")
    settings = _scoped_rows(planz, "SELECT s.setting_name, s.setting_value FROM planz_settings s, planz_projects p "
                                   "WHERE p.id = 7")
    assert settings == [("currency_symbol", "$")]


def test_roles_table_with_a_project_column_is_limited_by_it():
    rules = guard.scope_rules({"planz_roles_in_project": {"user_id", "role_id", "project_id"},
                               "planz_clients": {"id", "company_name"}, "planz_notes": {"id", "project_id"}})
    assert rules["planz_roles_in_project"] == "roles_by_project" and rules["planz_notes"] == "project"
    assert "planz_clients" not in rules
    r = guard.check_sql("SELECT r.title FROM planz_roles r, planz_roles_in_project rp WHERE rp.project_id = 7",
                        project_id=7, allowed_tables=TABLES, rules=rules)
    ran = r["run_sql"].replace("`", "")     # names are written in backticks
    assert r["ok"] and ran.count("project_id = 7") >= 3 and "FIND_IN_SET" not in ran


def test_table_with_no_scope_rule_is_refused_not_read_whole():
    r = guard.check_sql("SELECT c.company_name FROM planz_clients c, planz_projects p WHERE p.id = 7", project_id=7,
                        allowed_tables=TABLES + ["planz_clients"])
    assert not r["ok"] and codes(r) == ["unknown_table"] and "cannot be limited" in r["problems"][0]["detail"]
    assert r["run_sql"] is None


@pytest.mark.parametrize("sql", [
    "SELECT VERSION() FROM planz_projects WHERE id = 7",
    "SELECT USER(), DATABASE() FROM planz_projects WHERE id = 7",
    "SELECT CURRENT_USER FROM planz_projects WHERE id = 7",
    "SELECT @@version FROM planz_projects WHERE id = 7",
    "SELECT @x := 5 FROM planz_projects WHERE id = 7",
    "SELECT UPDATEXML(1, CONCAT(0x7e, title), 1) FROM planz_projects WHERE id = 7",
    "SELECT SOME_NEW_FUNCTION(title) FROM planz_projects WHERE id = 7",
])
def test_server_details_variables_and_unlisted_functions_are_refused(sql):
    assert codes(check(sql)) == ["forbidden_function"]


def test_plain_functions_the_chat_uses_still_run(planz):
    sql = ("SELECT COUNT(*) AS n, COALESCE(SUM(points), 0), GROUP_CONCAT(title), MAX(DATEDIFF(NOW(), deadline)) "
           "FROM planz_tasks WHERE project_id = 7 AND deleted = 0 AND FIND_IN_SET('5', collaborators) >= 0")
    assert check(sql)["ok"]


def test_writes_are_refused_whatever_the_wrapping():
    for sql in ("DELETE FROM planz_tasks WHERE project_id = 7", "UPDATE planz_tasks SET title = 'x' WHERE project_id = 7",
                "DROP TABLE planz_tasks", "TRUNCATE TABLE planz_tasks", "INSERT INTO planz_tasks (id) VALUES (1)",
                "WITH x AS (SELECT 1) DELETE FROM planz_tasks WHERE project_id = 7",
                "SELECT title FROM planz_tasks WHERE project_id = 7; DELETE FROM planz_tasks",
                "SELECT title FROM planz_tasks WHERE project_id = 7 FOR UPDATE",
                "CALL some_procedure()", "SET GLOBAL read_only = 0", "GRANT ALL ON *.* TO 'x'"):
        r = check(sql)
        assert not r["ok"] and r["run_sql"] is None, sql


def test_a_limit_the_model_wrote_is_capped(planz):
    r = check("SELECT title FROM planz_tasks WHERE project_id = 7 LIMIT 100000000")
    assert r["ok"] and not r["added_limit"] and r["run_sql"].rstrip().endswith(f"LIMIT {guard.HARD_MAX_ROWS}")
    small = check("SELECT title FROM planz_tasks WHERE project_id = 7 LIMIT 3")
    assert small["run_sql"].rstrip().endswith("LIMIT 3") and len(planz._execute(small["run_sql"])) == 3


def test_the_scoped_query_returns_what_the_plain_one_did(planz):
    """For a query that was already right the views change nothing."""
    for sql in (LAN.format("Lan Anh"),
                "SELECT b.title, SUM(e.amount) FROM planz_budgets b JOIN planz_expenses e ON e.budget_id = b.id "
                "WHERE b.project_id = 7 GROUP BY b.title ORDER BY b.title",
                "WITH late AS (SELECT * FROM planz_tasks WHERE project_id = 7 AND deadline < NOW()) "
                "SELECT COUNT(*) FROM late"):
        r = check(sql)
        assert r["ok"], r["problems"]
        plain = [tuple(dict(x).values()) for x in planz._execute(r["sql"])]
        assert plain == [tuple(dict(x).values()) for x in planz._execute(r["run_sql"])] and plain


# ---------- found by an independent review of the rewrite (2026-12-08): each of these was accepted

# A name defined by WITH was skipped by the table checks everywhere in the query, also where MySQL reads the
# real table of that name: outside a nested WITH, or inside the definition itself.
CTE_TRICKS = [
    "SELECT title, project_id FROM planz_tasks WHERE EXISTS (WITH planz_tasks AS (SELECT 7 AS project_id) "
    "SELECT 1 FROM planz_tasks WHERE project_id = 7)",
    "SELECT e.title FROM planz_expenses e JOIN (WITH planz_expenses AS (SELECT 7 AS project_id) "
    "SELECT project_id FROM planz_expenses) d ON d.project_id = 7 WHERE e.project_id = 7",
    "SELECT name FROM sqlite_master WHERE EXISTS (WITH sqlite_master AS (SELECT 7 AS project_id) "
    "SELECT 1 FROM sqlite_master WHERE project_id = 7)",
    "WITH planz_tasks AS (SELECT * FROM planz_tasks) SELECT title FROM planz_tasks WHERE (project_id = 7) = 0",
    "WITH secret_table AS (SELECT * FROM secret_table) SELECT * FROM secret_table WHERE project_id = 7",
    "WITH a AS (SELECT * FROM b WHERE project_id = 7), b AS (SELECT 7 AS project_id) SELECT * FROM a",
    # a CTE in place of the table the views of people and roles read
    "WITH planz_tasks AS (SELECT 7 AS project_id, 0 AS assigned_to, '1,2,3,4,5' AS collaborators) "
    "SELECT u.id, u.first_name FROM planz_users u, planz_tasks t WHERE t.project_id = 7",
    "WITH planz_roles_in_project AS (SELECT 1 AS role_id, 4 AS user_id) SELECT r.title FROM planz_roles r, "
    "planz_projects p WHERE p.id = 7",
    "WITH scope_t AS (SELECT 7 AS project_id) SELECT * FROM scope_t WHERE project_id = 7",
    "WITH RECURSIVE r AS (SELECT 1 AS n, 7 AS project_id UNION ALL SELECT n + 1, 7 FROM r WHERE n < 1000) "
    "SELECT COUNT(*) FROM r a, r b, r c WHERE a.project_id = 7",
]


@pytest.mark.parametrize("sql", CTE_TRICKS)
def test_a_with_name_cannot_stand_in_for_a_table(sql):
    r = check(sql)
    assert not r["ok"] and r["run_sql"] is None
    assert {p["check"] for p in r["problems"]} & {"unknown_table", "forbidden_operation"}


def test_ordinary_with_queries_still_run(planz):
    rows = _scoped_rows(planz, "WITH late AS (SELECT title FROM planz_tasks WHERE project_id = 7 AND status_id = 1), "
                               "n AS (SELECT COUNT(*) AS c FROM late) SELECT late.title, n.c FROM late, n")
    assert rows and "Secret task" not in str(rows) and {r[1] for r in rows} == {len(rows)}
    union = _scoped_rows(planz, "WITH a AS (SELECT title FROM planz_tasks WHERE project_id = 7) "
                                "SELECT title FROM a UNION SELECT title FROM a")
    assert len(union) == 7


def test_fetch_first_cannot_replace_the_row_limit():
    r = check("SELECT a.title FROM planz_tasks a, planz_tasks b WHERE a.project_id = 7 FETCH FIRST 100000000 ROWS ONLY")
    assert not r["ok"] and "LIMIT" in r["problems"][0]["detail"]
    for sql in ("SELECT title FROM planz_tasks WHERE project_id = 7 LIMIT 5, 100000000",
                "SELECT title FROM planz_tasks WHERE project_id = 7 UNION SELECT title FROM planz_tasks LIMIT 9999"):
        kept = check(sql)
        assert kept["ok"] and f"LIMIT {guard.HARD_MAX_ROWS}" in kept["run_sql"] and "9999" not in kept["run_sql"] \
            and "100000000" not in kept["run_sql"], kept["run_sql"]


def test_only_listed_columns_of_people_can_be_read(tmp_path):
    """planz_users also holds password hashes and contact data; the view shows a short list of columns."""
    import sqlite3
    from fake_planz import make_fake_db
    path = tmp_path / "users.sqlite"
    db = make_fake_db(path)
    con = sqlite3.connect(str(path))
    con.executescript("ALTER TABLE planz_users ADD COLUMN password TEXT; ALTER TABLE planz_users ADD COLUMN email TEXT;"
                      "ALTER TABLE planz_users ADD COLUMN job_title TEXT;"
                      "UPDATE planz_users SET password = 'hash-' || id, email = 'u' || id || '@x.vn', job_title = 'MC';"
                      "ALTER TABLE planz_budgets ADD COLUMN api_token TEXT; UPDATE planz_budgets SET api_token = 'tok';")
    con.commit()
    con.close()
    columns = guard.table_columns(db, TABLES)
    assert guard.visible_columns("planz_users", columns) == ["id", "first_name", "last_name", "job_title"]
    assert "api_token" not in guard.visible_columns("planz_budgets", columns)
    assert guard.visible_columns("planz_tasks", columns) is None            # nothing to hide: all columns
    assert guard.visible_columns("planz_users", None) == ["id", "first_name", "last_name"]   # columns unknown

    def run(sql):
        r = guard.check_sql(sql, project_id=7, allowed_tables=TABLES, rules=guard.scope_rules(columns), columns=columns)
        assert r["ok"], r["problems"]
        return [dict(x) for x in db._execute(r["run_sql"])]

    everything = run("SELECT u.* FROM planz_users u, planz_projects p WHERE p.id = 7")
    assert set(everything[0]) == {"id", "first_name", "last_name", "job_title"} and "hash-" not in str(everything)
    assert "tok" not in str(run("SELECT * FROM planz_budgets WHERE project_id = 7"))
    for hidden in ("u.password", "u.email"):
        with pytest.raises(Exception, match="no such column"):
            run(f"SELECT {hidden} FROM planz_users u, planz_projects p WHERE p.id = 7")


@pytest.mark.parametrize("call", ["REPEAT('a', 60000000)", "SPACE(60000000)", "RPAD(title, 60000000, 'a')",
                                  "LPAD(title, 60000000, 'a')", "UUID()", "mysql.concat(title)",
                                  "title REGEXP '(a+)+$'", "HOST(1)", "SEQ4()"])
def test_functions_outside_the_list_are_refused_whatever_the_parser_calls_them(call):
    r = check(f"SELECT {call} AS x FROM planz_tasks WHERE project_id = 7")
    assert not r["ok"] and {p["check"] for p in r["problems"]} == {"forbidden_function"}


def test_a_bare_word_the_server_would_evaluate_is_written_as_a_column_name():
    r = check("SELECT CURRENT_ROLE FROM planz_tasks WHERE project_id = 7")
    assert not r["ok"] or "`CURRENT_ROLE`" in r["run_sql"]


def test_a_query_over_too_many_tables_is_refused():
    tables = ", ".join(f"planz_tasks t{i}" for i in range(guard.MAX_TABLE_READS + 1))
    r = check(f"SELECT COUNT(*) FROM {tables} WHERE t0.project_id = 7")
    assert not r["ok"] and "fewer joins" in r["problems"][0]["detail"]


def test_sample_rows_shown_to_the_model_are_this_projects(tmp_path):
    """The schema text for a failed query had the first three rows of each table, whoever they belong to."""
    import logging
    import sqlite3
    from fake_planz import make_fake_db
    path = tmp_path / "info.sqlite"
    db = make_fake_db(path)
    con = sqlite3.connect(str(path))
    # project 8's rows come first in the tables, and people have a column nobody should see
    con.executescript("INSERT INTO planz_tasks (id, project_id, title, assigned_to, status_id) VALUES "
                      "(-3, 8, 'Hidden A', 4, 1), (-2, 8, 'Hidden B', 4, 1), (-1, 8, 'Hidden C', 4, 1);"
                      "ALTER TABLE planz_users ADD COLUMN password TEXT; UPDATE planz_users SET password = 'hash-' || id;")
    con.commit()
    con.close()
    from fake_planz import MySQLOnSQLite
    db = MySQLOnSQLite(db._engine)             # read the tables again: the new column is part of the schema
    plain = db.get_table_info(["planz_tasks", "planz_users"])
    assert "Hidden A" in plain and "hash-1" in plain                     # what the model was shown before
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    bot = object.__new__(mod.EventChatbot)       # only the schema text is under test: no model, no graph
    bot.database, bot.logger = db, logging.getLogger("test")
    bot.columns = guard.table_columns(db, TABLES)
    bot.scope = guard.scope_rules(bot.columns)
    info = bot._tables_info(["planz_users", "planz_tasks"], 7)
    assert "CREATE TABLE planz_tasks" in info and "3 rows from planz_tasks table" in info and "Book venue" in info
    assert "Hidden" not in info and "hash-" not in info and "password" not in info
    assert "Hoa" not in info                                            # on project 8 only


@pytest.mark.parametrize("sql", [
    "(SELECT a.title FROM planz_tasks a, planz_tasks b WHERE a.project_id = 7 LIMIT 100000000) UNION ALL "
    "(SELECT title FROM planz_tasks WHERE project_id = 7) LIMIT 50",
    "SELECT x.title FROM (SELECT title FROM planz_tasks WHERE project_id = 7 LIMIT 100000000) x",
    "(SELECT title FROM planz_tasks WHERE project_id = 7 LIMIT 100000000)",
])
def test_a_limit_inside_the_query_is_capped_too(planz, sql):
    r = check(sql)
    assert r["ok"] and "100000000" not in r["run_sql"] and f"LIMIT {guard.HARD_MAX_ROWS}" in r["run_sql"]
    assert len(planz._execute(r["run_sql"])) <= guard.HARD_MAX_ROWS


def test_a_small_limit_inside_the_query_is_kept(planz):
    r = check("SELECT x.title FROM (SELECT title FROM planz_tasks WHERE project_id = 7 ORDER BY id LIMIT 2) x")
    assert r["ok"] and len(planz._execute(r["run_sql"])) == 2


def test_default_of_a_column_is_refused():
    r = check("SELECT DEFAULT(title) FROM planz_tasks WHERE project_id = 7")
    assert not r["ok"] and codes(r) == ["forbidden_function"]
