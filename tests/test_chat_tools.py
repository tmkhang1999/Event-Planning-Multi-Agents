"""Tools-first chat: common questions are answered by fixed queries written in code; the model only picks
the tool and its parameters, and code matches names. Text-to-SQL is the fallback.

Written before the code (test-first). Runs on the fake PlanZ database.
"""
import json
import re
from pathlib import Path

import pytest

from conftest import import_graph_module
from fake_planz import ME, PROJECT, make_fake_db
from test_sql_gold import matches_case

tools = import_graph_module("modules.services.graphs.event_database.chat_tools")
guard = import_graph_module("modules.services.graphs.event_database.sql_guard")
GOLD = json.loads((Path(__file__).parent / "sql_gold.json").read_text(encoding="utf-8"))
LINK = "https://app.example/tasks/"


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return make_fake_db(tmp_path_factory.mktemp("tools") / "planz.sqlite")


def run(db, **choice):
    return tools.run_tool(tools.ToolChoice(**choice), db, project_id=PROJECT, user_id=ME, workspace_link=LINK)


TOOL_CASES = [c for c in GOLD["cases"] if c["tool"]]


@pytest.mark.parametrize("case", TOOL_CASES, ids=lambda c: c["id"])
def test_gold_tool_answers_its_question(case, db):
    out = run(db, **case["tool"])
    ok, why = matches_case(case, out["rows"])
    assert ok, f"{why}\nSQL: {out['sql']}"


def test_every_tool_query_passes_the_guard(db):
    """Tools are code, but the same rules hold: one SELECT, allowed tables, this project only."""
    seen = set()
    for case in TOOL_CASES:
        out = run(db, **case["tool"])
        sql = re.sub(r":project_id\b", str(PROJECT), out["sql"])
        sql = re.sub(r":\w+", "'x'", sql)  # other bound values are not part of the checks
        checked = guard.check_sql(sql, project_id=PROJECT, allowed_tables=db.get_usable_table_names())
        assert checked["ok"], (case["tool"], checked["problems"])
        seen.add(case["tool"]["tool"])
    assert seen == set(tools.TOOL_NAMES) - {"none"}  # the gold set covers every tool


def test_values_are_bound_not_pasted(db):
    out = run(db, tool="list_tasks", person="Lan", status="late")
    assert "Lan" not in out["sql"] and str(PROJECT) not in out["sql"]
    assert out["params"]["project_id"] == PROJECT


@pytest.mark.parametrize("person,who", [("Lan", "Lan Anh Nguyen"), ("lan anh nguyen", "Lan Anh Nguyen"),
                                        ("James", "James Nguyen"), ("khang pham", "Khang Pham")])
def test_people_are_matched_in_code(db, person, who):
    out = run(db, tool="list_tasks", person=person)
    assert out["matched"]["person"] == who


def test_someone_from_another_project_is_not_found(db):
    out = run(db, tool="list_tasks", person="Hoa")  # Hoa works on project 8 only
    assert out["rows"] == [] and "Hoa" in out["note"] and "Lan Anh Nguyen" in out["note"]


def test_categories_and_milestones_are_matched(db):
    assert run(db, tool="budget_by_category", category="catring")["matched"]["category"] == "Catering"
    assert run(db, tool="milestones", milestone="wedding")["matched"]["milestone"] == "Wedding day"
    missing = run(db, tool="expenses", category="Fireworks")
    assert missing["rows"] == [] and "Fireworks" in missing["note"] and "Venue" in missing["note"]


def test_me_needs_a_user_id(db):
    out = tools.run_tool(tools.ToolChoice(tool="list_tasks", person="me"), db, project_id=PROJECT, user_id=None,
                         workspace_link=LINK)
    assert out["rows"] == [] and "user" in out["note"].lower()


def test_limit_is_capped(db):
    assert run(db, tool="expenses", limit=10_000)["params"]["limit"] == tools.MAX_ROWS


def test_none_is_not_runnable(db):
    with pytest.raises(ValueError):
        run(db, tool="none")


def test_notes_are_ascii(db):
    assert run(db, tool="list_tasks", person="Hoa")["note"].isascii()


# ---------- fields the model filled but the question never asked for ----------

@pytest.mark.parametrize("question,field,value", [
    ("Show my tasks", "without", "budget"),
    ("Which tasks are done?", "person", "me"),
    ("Which categories are over budget?", "category", "Decoration"),
    ("List the milestones", "milestone", "Engagement"),
    ("Show the tasks of Lan", "person", "James"),
])
def test_ungrounded_fields_are_dropped(question, field, value):
    choice, dropped = tools.ground(tools.ToolChoice(tool="list_tasks", **{field: value}), question)
    assert getattr(choice, field) == tools.ToolChoice.model_fields[field].default
    assert dropped == [field]


@pytest.mark.parametrize("question,field,value", [
    ("Which tasks have no budget?", "without", "budget"),
    ("Cong viec nao chua co ngan sach?", "without", "budget"),
    ("Which of my tasks are late?", "person", "me"),
    ("Cong viec cua toi", "person", "me"),
    ("Show the tasks of Lan", "person", "Lan"),
    ("How much did we spend on catering?", "category", "Catering"),
    ("Ti\u1ebfn \u0111\u1ed9 m\u1ed1c Wedding day", "milestone", "wedding day"),
])
def test_grounded_fields_are_kept(question, field, value):
    choice, dropped = tools.ground(tools.ToolChoice(tool="list_tasks", **{field: value}), question)
    assert getattr(choice, field) == value and dropped == []


@pytest.mark.parametrize("lang", ["question", "question_vi"])
@pytest.mark.parametrize("case", TOOL_CASES, ids=lambda c: c["id"])
def test_gold_tool_fields_survive_grounding(case, lang):
    """The right choice must not be cut down by ground(), in either language."""
    choice = tools.ToolChoice(**case["tool"])
    assert tools.ground(choice, case[lang]) == (choice, [])


@pytest.mark.parametrize("person,me", [("Minh", False), ("minh", False), ("m\u00ecnh", True), ("t\u00f4i", True), ("me", True)])
def test_the_name_minh_is_not_me(db, person, me):
    out = run(db, tool="list_tasks", person=person)
    assert (out["matched"].get("person") == "the user asking") is me, out["matched"]


# ---------- a tool that cannot use a field the model filled does not fit the question ----------

@pytest.mark.parametrize("choice", [
    {"tool": "list_tasks", "status": "late", "milestone": "Engagement"},
    {"tool": "task_counts", "status": "todo", "person": "Minh"},
    {"tool": "members", "category": "Plan music"},
    {"tool": "expenses", "category": "Venue", "person": "Minh"},
])
def test_fields_a_tool_cannot_use_mean_it_does_not_fit(choice):
    assert tools.unused_fields(tools.ToolChoice(**choice))


@pytest.mark.parametrize("choice", [
    {"tool": "budget_by_category", "status": "done", "category": "Venue", "order": "recent", "limit": 1},
    {"tool": "milestones", "limit": 1, "status": "late"},
    {"tool": "budget_summary", "person": "me"},  # "Minh da chi..." = "we spent"
    {"tool": "budget_by_category", "category": "Decoration", "without": "deadline"},  # "...co du khong?"
])
def test_enum_noise_does_not_count(choice):
    """Small models fill status, order and limit on most calls; tools that ignore them still fit."""
    assert tools.unused_fields(tools.ToolChoice(**choice)) == []


@pytest.mark.parametrize("case", TOOL_CASES, ids=lambda c: c["id"])
def test_gold_tool_choices_fit(case):
    assert tools.unused_fields(tools.ToolChoice(**case["tool"])) == []


# ---------- status and without need their words in the question ----------

@pytest.mark.parametrize("question,field,value,kept", [
    ("Cong viec nao chua co ngan sach?", "status", "todo", False),   # 'chua' is not 'chua bat dau'
    ("Viec nao cua James chua xong?", "status", "late", False),
    ("Viec nao cua James chua xong?", "status", "done", False),     # 'chua xong' is not done
    ("Viec nao cua James chua xong?", "status", "open", True),
    ("Which of James's tasks are not done yet?", "status", "open", True),
    ("Which tasks are overdue?", "status", "late", True),
    ("Viec nao cua James chua xong?", "without", "budget", False),   # a negation, but no 'ngan sach'
    ("Ngan sach Decoration co du khong?", "without", "budget", False),  # 'khong' only ends the question
    ("Tasks nobody is assigned to", "without", "assignee", True),
])
def test_status_and_without_need_their_words(question, field, value, kept):
    choice, dropped = tools.ground(tools.ToolChoice(tool="list_tasks", **{field: value}), question)
    assert (dropped == []) is kept, (choice, dropped)


def test_open_means_not_done(db):
    titles = {r["title"] for r in run(db, tool="list_tasks", status="open", person="me")["rows"]}
    assert titles == {"Book venue", "Hire photographer", "Plan music"}


def test_nulls_mean_defaults():
    """Fields are nullable so a model is not forced to invent a value for every one of them."""
    choice = tools.ToolChoice(tool="members", status=None, person=None, without=None, category=None,
                              milestone=None, order=None, limit=None, unsupported=None)
    assert choice == tools.ToolChoice(tool="members")


@pytest.mark.parametrize("unsupported,fits", [("", True), ("  ", True), ("a role filter (planner)", False)])
def test_unsupported_needs_text_to_sql(unsupported, fits):
    assert (tools.unused_fields(tools.ToolChoice(tool="members", unsupported=unsupported)) == []) is fits


@pytest.mark.parametrize("value", ["none", "None.", "null", "N/A", "nothing", "-"])
def test_unsupported_placeholders_are_empty(value):
    assert tools.unused_fields(tools.ToolChoice(tool="members", unsupported=value)) == []


@pytest.mark.parametrize("lang", ["question", "question_vi"])
@pytest.mark.parametrize("case", TOOL_CASES, ids=lambda c: c["id"])
def test_gold_tool_questions_stay_in_scope(case, lang):
    assert tools.out_of_scope(tools.ToolChoice(**case["tool"]), case[lang]) is None


@pytest.mark.parametrize("tool,question", [
    ("task_counts", "How many tasks does each person have?"),
    ("task_counts", "Tung nguoi co bao nhieu viec?"),
    ("members", "Which member joined first?"),
    ("milestones", "What is the next milestone?"),
    ("milestones", "Cột mốc cuối cùng là gì?"),
    ("list_tasks", "Which task is due earliest?"),
])
def test_per_person_and_first_last_questions_leave_the_fixed_query(tool, question):
    assert tools.out_of_scope(tools.ToolChoice(tool=tool), question)


@pytest.mark.parametrize("tool,question", [
    ("task_counts", "How many tasks per status?"),
    ("expenses", "What was the latest expense?"),
    ("list_tasks", "Show the tasks of Lan"),
])
def test_ordinary_questions_keep_the_fixed_query(tool, question):
    assert tools.out_of_scope(tools.ToolChoice(tool=tool), question) is None


def test_members_tool_shows_only_roles_of_this_project(tmp_path):
    import sqlite3
    path = tmp_path / "m.sqlite"
    other = make_fake_db(path)
    con = sqlite3.connect(str(path))
    con.executescript("""DROP TABLE planz_roles_in_project;
        CREATE TABLE planz_roles_in_project (user_id INTEGER, role_id INTEGER, project_id INTEGER);
        INSERT INTO planz_roles VALUES (3, 'Party host');
        INSERT INTO planz_roles_in_project VALUES (1, 1, 7), (1, 3, 8), (2, 2, 8), (5, 2, 7);""")
    con.commit()
    con.close()
    rows = run(other, tool="members")["rows"]
    roles = {r["first_name"]: r["role"] for r in rows}
    assert roles["Lan Anh"] == "Bride" and roles["Minh"] == "No Role Assigned" and len(roles) == len(rows)
    # a role nobody on this project holds is not a role the tool knows
    assert set(tools._roles(other, PROJECT)) == {"Bride", "Planner"}
