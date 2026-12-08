"""Query builder: specs run on the fake PlanZ database return the right rows, and names are matched safely."""
import datetime as dt

import pytest

from conftest import import_graph_module
from fake_planz import ME, PROJECT, make_fake_db

qb = import_graph_module("modules.services.graphs.event_database.query_builder")
guard = import_graph_module("modules.services.graphs.event_database.sql_guard")


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return make_fake_db(tmp_path_factory.mktemp("qb") / "planz.sqlite")


@pytest.fixture(scope="module")
def values(db):
    return qb.project_values(db, PROJECT)


def run(db, values, **spec):
    return qb.run(qb.QuerySpec(**spec), db, values, project_id=PROJECT, user_id=ME, workspace_link="L/")


def titles(out):
    return sorted(r["title"] for r in out["rows"])


def test_project_values_cover_people_on_tasks_and_collaborators(values):
    assert set(values["people"].values()) == {"Lan Anh Nguyen", "Minh Tran", "James Nguyen", "Khang Pham"}
    assert "Secret task" not in values["tasks"] and "Old deleted task" not in values["tasks"]


@pytest.mark.parametrize("spec,expected", [
    ({"subject": "tasks", "person": "Lan"}, ["Book venue", "Plan music"]),
    ({"subject": "tasks", "person": "me", "person_part": "collaborator"}, ["Book venue", "Plan music"]),
    ({"subject": "tasks", "person": "me", "person_part": "assignee"}, ["Hire photographer", "Order flowers"]),
    ({"subject": "tasks", "status": "overdue"}, ["Book venue", "Hire photographer"]),
    ({"subject": "tasks", "status": "late"}, ["Book venue", "Hire photographer", "Pay venue deposit"]),
    ({"subject": "tasks", "milestone": "engagement"}, ["Book venue", "Pay venue deposit"]),
    ({"subject": "tasks", "text": "venue"}, ["Book venue", "Pay venue deposit"]),
    ({"subject": "tasks", "date_from": "2099-01-01", "date_to": "2099-12-31"},
     ["Order flowers", "Plan music", "Print invitations"]),
    ({"subject": "tasks", "order": "latest", "limit": 1}, ["Plan music"]),
])
def test_task_specs(db, values, spec, expected):
    assert titles(run(db, values, **spec)) == expected


def test_counts_per_person_and_totals(db, values):
    per = {r["person"]: r["tasks"] for r in run(db, values, subject="tasks", measure="count", group_by="person")["rows"]}
    assert per == {"Minh Tran": 2, "Khang Pham": 2, "Lan Anh Nguyen": 1, "James Nguyen": 1}
    total = run(db, values, subject="expenses", measure="total")["rows"][0]
    assert total["total"] == 57000000 and total["currency"] == "VND"


def test_budgets_people_and_milestones(db, values):
    over = run(db, values, subject="budgets", over_budget=True)["rows"]
    assert [r["category"] for r in over] == ["Decoration"]
    # an overrun is given by amount and by share of the budget
    assert over[0]["percent_spent"] == round(100.0 * float(over[0]["spent"]) / float(over[0]["budget"]), 1) > 100
    assert [r["first_name"] for r in run(db, values, subject="people", role="planners")["rows"]] == ["Khang"]
    on_task = {r["first_name"]: r["part"] for r in run(db, values, subject="people", text="Plan music")["rows"]}
    assert on_task == {"James": "assignee", "Lan Anh": "collaborator", "Khang": "collaborator"}
    assert [r["title"] for r in run(db, values, subject="milestones", order="latest", limit=1)["rows"]] == ["Wedding day"]


def test_event_row_carries_the_milestone_dates(db, values):
    """The event day is a milestone, not the project's deadline."""
    row = run(db, values, subject="event")["rows"][0]
    assert "Wedding day (" in row["milestones"] and row["title"]


def test_collaborators_are_shown_as_names(db, values):
    row = run(db, values, subject="tasks", text="Plan music")["rows"][0]
    assert row["collaborators"] == "Lan Anh Nguyen, Khang Pham"


def test_unknown_or_shared_names_are_not_guessed(db, values):
    assert "No match" in run(db, values, subject="tasks", person="Zed")["note"]
    assert "No match" in run(db, values, subject="tasks", milestone="Honeymoon")["note"]
    shared = {1: "Minh Tran", 2: "Minh Le"}
    assert "could be" in qb.match_person("Minh", shared)[2]
    # plain 'Minh' is a name, only the accented 'minh' means the user asking
    assert run(db, values, subject="tasks", person="Minh")["matched"]["person"] == "Minh Tran"


def test_other_projects_never_show_up(db, values):
    out = run(db, values, subject="tasks")
    assert "Secret task" not in titles(out) and "Other project task" not in titles(out)


@pytest.mark.parametrize("spec", [
    {"subject": "tasks"}, {"subject": "tasks", "measure": "count", "group_by": "category"},
    {"subject": "expenses", "group_by": "month", "measure": "total"}, {"subject": "budgets"},
    {"subject": "budgets", "measure": "total"}, {"subject": "people"}, {"subject": "milestones"}, {"subject": "event"},
])
def test_built_sql_passes_the_guard(db, values, spec):
    built = qb.build(qb.QuerySpec(**spec), values, project_id=PROJECT, user_id=ME, workspace_link="")
    sql = built["sql"]
    for name, value in sorted(built["params"].items(), key=lambda kv: -len(kv[0])):
        sql = sql.replace(f":{name}", repr(value) if isinstance(value, str) else str(value))
    result = guard.check_sql(sql, project_id=PROJECT, allowed_tables=db.get_usable_table_names())
    assert result["ok"], result["problems"]


def test_calendar_weeks_start_on_monday():
    cal = qb.calendar(dt.date(2026, 12, 3))  # a Thursday
    assert (cal["week_start"], cal["next_start"], cal["next_end"]) == ("2026-11-30", "2026-12-07", "2026-12-13")
    assert (cal["last_month_start"], cal["last_month_end"]) == ("2026-11-01", "2026-11-30")


def test_nulls_become_defaults():
    spec = qb.QuerySpec(subject="tasks", status=None, person=None, limit=None, order=None)
    assert (spec.status, spec.person, spec.limit, spec.order) == ("any", "", 0, "")


def test_several_categories_at_once(db, values):
    out = run(db, values, subject="expenses", measure="total", category="Venue | decoration")
    assert out["rows"][0]["total"] == 55000000


def test_group_by_without_count_still_lists(db, values):
    """The model sometimes sets group_by on a 'which tasks' question; a list must stay a list."""
    out = run(db, values, subject="tasks", milestone="Engagement", status="late", group_by="status")
    assert titles(out) == ["Book venue", "Pay venue deposit"]


def test_milestone_dates_are_in_the_prompt(values):
    # Without them the model asked "which date is the wedding?" instead of reading the milestone.
    text = qb.prompt_text(values, dt.date(2026, 12, 2))
    for title, day in values["milestone_dates"].items():
        assert f"{title} ({day})" in text


ca = import_graph_module("modules.services.graphs.event_database.chat_action")


@pytest.mark.parametrize("scope,previous,how", [
    ("own", False, "own"),
    ("own", True, "own"),
    ("continues_previous", True, "continued"),     # "only the overdue ones" after "my tasks"
    ("continues_previous", False, "dropped"),      # nothing about the asker to continue
    ("not_own", True, "dropped"),                  # the whole team now, whatever the turn before asked
    ("not_own", False, "dropped"),
    (None, False, "unchecked"),                    # the small question could not be asked: the filter stands
])
def test_a_me_filter_is_kept_by_what_the_small_question_says(scope, previous, how):
    assert ca.keeps_self(scope, previous) == how


def test_the_small_question_is_plain_ascii_and_names_its_three_answers():
    text = ca.WHOSE_PROMPT.format(user="Lan Nguyen", previous="(none)", message="viec cua em")
    assert text.isascii() and "Lan Nguyen" in text and "viec cua em" in text
    assert set(ca.WhoseRows.model_fields["scope"].annotation.__args__) == {"own", "continues_previous", "not_own"}


def test_the_askers_own_name_is_the_same_filter_as_me():
    spec = qb.QuerySpec(subject="tasks", person="me", person_part="assignee", status="open", person_words="x")
    assert ca.is_self(spec.person) and not ca.is_self("Lan")
    team = ca.without_self(spec)
    assert team.person == "" and team.person_words == "" and team.person_part == "any" and team.status == "open"
    assert ca.is_self("Linh Pham Ngoc", asker="Linh Ph\u1ea1m Ng\u1ecdc")
    assert not ca.is_self("Linh Pham Ngoc", asker="Someone Else")


_TWO_MINHS = {1: "H\u00e0 Nguy\u1ec5n Thu", 2: "Minh Nguy\u1ec5n \u0110\u1ee9c", 3: "Minh Tr\u1ea7n V\u0103n",
              4: "Linh Ph\u1ea1m Ng\u1ecdc"}


@pytest.mark.parametrize("message,last_person,expected", [
    ("Minh xong viec chua b", None, "Minh"),  # two Minhs: the builder must ask which one
    ("Minh Nguyen Duc xong chua", None, None),  # full name, accents left out
    ("minh duc xong chua", None, None),  # enough to tell them apart
    ("Minh xong chua", "Minh", None),  # the last turn asked "which Minh"; this one answers it
    ("vi\u1ec7c c\u1ee7a m\u00ecnh xong ch\u01b0a", None, None),  # "m\u00ecnh" is "me", not the name Minh
    ("anh Duc xong chua", None, None),  # the model did not take "Minh" from the message
])
def test_a_full_name_the_user_did_not_say_is_cut_back(message, last_person, expected):
    spec = qb.QuerySpec(subject="tasks", person="Minh Nguy\u1ec5n \u0110\u1ee9c")
    short = ca.narrow_to_said_name(spec, message, _TWO_MINHS, last_person)
    assert (short.person if short else None) == expected
    # the user told them apart by role, in words the stored role titles do not match
    said_role = "Minh b\u00ean ch\u1ee5p \u1ea3nh \u1ea5y, album l\u1ea5y \u0111\u01b0\u1ee3c ch\u01b0a"
    assert ca.narrow_to_said_name(spec, said_role, _TWO_MINHS, because="b\u00ean ch\u1ee5p \u1ea3nh") is None
    assert ca.narrow_to_said_name(spec, "Minh xong chua", _TWO_MINHS, because="Minh").person == "Minh"
    assert ca.narrow_to_said_name(spec, "Minh xong chua", _TWO_MINHS, because="the planner").person == "Minh"
    assert ca.narrow_to_said_name(spec, "Minh xong chua", _TWO_MINHS, because="planner",
                                  context="User: Minh planner lam gi") is None
    one_linh = qb.QuerySpec(subject="tasks", person="Linh Ph\u1ea1m Ng\u1ecdc")
    assert ca.narrow_to_said_name(one_linh, "Linh xong chua", _TWO_MINHS) is None  # only one Linh


def test_sql_that_keeps_only_the_asker_is_caught():
    asker = "Linh Ph\u1ea1m Ng\u1ecdc"
    by_name = "WHERE first_name = 'Linh' AND last_name = 'Ph\u1ea1m Ng\u1ecdc' AND deleted = 0"
    assert ca.sql_filters_to_asker(by_name, asker, 4)
    assert ca.sql_filters_to_asker("WHERE t.assigned_to = 4 AND t.deleted = 0", None, 4)
    assert ca.sql_filters_to_asker("OR FIND_IN_SET('4', collaborators)", None, 4)
    assert not ca.sql_filters_to_asker("WHERE t.assigned_to = 41", asker, 4)
    assert not ca.sql_filters_to_asker("WHERE t.project_id = 7 AND t.status_id <> 3", asker, 4)


# ---------- full rows of items found by search (lookup)

class _Item:
    def __init__(self, kind, id):
        self.kind, self.id = kind, id


def test_item_details_keep_the_order_and_read_each_kind(db, values):
    items = [_Item("expense", 3), _Item("task", 6), _Item("deleted_task", 5), _Item("category", 3), _Item("milestone", 1)]
    rows = qb.item_details(db, items, values, project_id=PROJECT, workspace_link="L/")
    assert [(r["kind"], r["title"]) for r in rows] == [
        ("expense", "Flowers"), ("task", "Plan music"), ("task", "Old deleted task"), ("category", "Decoration"),
        ("milestone", "Engagement")]
    music, deleted, decor, engagement = rows[1], rows[2], rows[3], rows[4]
    assert music["collaborators"] == "Lan Anh Nguyen, Khang Pham" and music["task_link"] == "L/6"
    assert deleted["status"] == "deleted"
    assert decor["budget"] == 20000000 and decor["spent"] == 25000000 and decor["remaining"] == -5000000
    assert engagement["tasks"] == 2 and "id" not in engagement


def test_item_details_show_a_task_with_its_notes_and_matching_expense(db, values):
    venue = qb.item_details(db, [_Item("task", 7), _Item("task", 1)], values, project_id=PROJECT, workspace_link="")
    assert "Venue deposit" in venue[0]["related_expenses"]
    assert venue[1]["description"] == "Call three restaurants"


def test_item_details_never_read_another_project(db, values):
    assert qb.item_details(db, [_Item("task", 9), _Item("expense", 4)], values, project_id=PROJECT,
                           workspace_link="") == []


def test_one_item_examples_are_left_out_for_the_action_step(values):
    """The action step has lookup for questions about one item; the older flow keeps the spec examples."""
    today = dt.date(2026, 12, 2)
    assert "cake tasting" in qb.prompt_text(values, today)
    assert "cake tasting" not in qb.prompt_text(values, today, one_item=False)


# ---------- tasks of a role, and the prompt without the title list

def test_tasks_of_the_people_with_a_role(db, values):
    assert titles(run(db, values, subject="tasks", role="planners")) == ["Hire photographer", "Order flowers"]
    assert qb.ignored_filters(qb.QuerySpec(subject="tasks", role="Planner")) == {}


def test_task_titles_can_be_left_out_of_the_prompt(values):
    today = dt.date(2026, 12, 2)
    assert "Book venue" in qb.prompt_text(values, today)
    short = qb.prompt_text(values, today, titles=0)
    assert "Book venue" not in short and "not listed" in short and "Lan Anh Nguyen" in short


def test_a_second_person_and_a_title_to_leave_out(db, values):
    assert titles(run(db, values, subject="tasks", person="Lan", also_person="me")) == ["Book venue", "Plan music"]
    assert titles(run(db, values, subject="tasks", person="Lan", also_person="James")) == ["Plan music"]
    assert titles(run(db, values, subject="tasks", text="venue", not_text="deposit")) == ["Book venue"]
    assert "Book venue" in titles(run(db, values, subject="tasks", text="deposit", not_text="Deposit"))
    # words no title has are said, not skipped: the list would pass for a shortened one
    assert run(db, values, subject="tasks", not_text="zeppelin hangar")["note"]
    assert qb.ignored_filters(qb.QuerySpec(subject="budgets", also_person="Lan")) == {"also_person": "Lan"}


def test_two_results_are_set_against_each_other_by_code(db, values):
    def fig(**spec):
        return qb.figure(qb.QuerySpec(**spec), run(db, values, **spec))
    spent, budget = fig(subject="expenses", measure="total"), fig(subject="budgets", measure="total")
    assert spent == {"what": "amount spent", "value": 57000000} and budget["value"] > 0
    both = qb.combine(spent, budget)
    assert both["first_minus_second"] == 57000000 - budget["value"]
    assert both["first_as_percent_of_second"] == round(100 * 57000000 / budget["value"], 1)
    assert "first_plus_second" not in both      # money spent plus money planned is not a figure
    # a small count comes back as its rows; the figure is still the number
    late, all_tasks = fig(subject="tasks", measure="count", status="overdue"), fig(subject="tasks", measure="count")
    assert late == {"what": "tasks", "value": 2} and qb.combine(late, all_tasks)["first_plus_second"] == 2 + all_tasks["value"]
    one, other = fig(subject="tasks", text="Book venue"), fig(subject="tasks", text="Plan music")
    days = qb.combine(one, other)
    assert days["days_from_first_to_second"] == (dt.date.fromisoformat(days["second"]["date"])
                                                 - dt.date.fromisoformat(days["first"]["date"])).days
    assert qb.combine(late, one) is None and fig(subject="tasks", measure="count", group_by="person") is None


# ---------- roles belong to a project

def _db_with_roles(path, schema_sql: str):
    """The fake database with the roles-in-project table replaced (the cached columns are per engine)."""
    import sqlite3
    db = make_fake_db(path)
    con = sqlite3.connect(str(path))
    con.executescript("DROP TABLE planz_roles_in_project;" + schema_sql)
    con.commit()
    con.close()
    return db


def test_roles_offered_are_only_those_held_by_people_of_this_project(tmp_path):
    # Hoa (user 4) works only on the other project; her role is not a word this project's chat should know
    db = _db_with_roles(tmp_path / "a.sqlite", """
        CREATE TABLE planz_roles_in_project (user_id INTEGER, role_id INTEGER);
        INSERT INTO planz_roles VALUES (3, 'Party host');
        INSERT INTO planz_roles_in_project VALUES (1, 1), (5, 2), (4, 3);""")
    found = qb.project_values(db, PROJECT)
    assert set(found["roles"]) == {"Bride", "Planner"} and found["role_scope"] == ""


def test_a_role_held_in_another_project_does_not_show_in_this_one(tmp_path):
    # Schema where the table says which project a role is for: Lan Anh is Bride here and Party host there
    db = _db_with_roles(tmp_path / "b.sqlite", """
        CREATE TABLE planz_roles_in_project (user_id INTEGER, role_id INTEGER, project_id INTEGER);
        INSERT INTO planz_roles VALUES (3, 'Party host');
        INSERT INTO planz_roles_in_project VALUES (1, 1, 7), (1, 3, 8), (5, 2, 7), (2, 2, 8);""")
    found = qb.project_values(db, PROJECT)
    assert set(found["roles"]) == {"Bride", "Planner"} and "project_id" in found["role_scope"]
    people = {r["first_name"]: r["role"] for r in run(db, found, subject="people")["rows"]}
    assert people["Lan Anh"] == "Bride" and people["Minh"] == "No role" and people["Khang"] == "Planner"
    assert len(people) == len(run(db, found, subject="people")["rows"])        # one row a person, no second role
    # Minh is a Planner in the other project only, so his tasks are not "the planners' tasks" here
    assert titles(run(db, found, subject="tasks", role="planners")) == ["Hire photographer", "Order flowers"]


def test_the_other_scope_of_a_follow_up_that_names_no_part():
    before = {"subject": "tasks", "category": "Venue", "status": "open"}
    kept = qb.QuerySpec(subject="tasks", category="Venue", measure="count")
    other, which = ca.other_scope(kept, before)
    assert which == "whole" and other.category == "" and other.measure == "count"
    dropped = qb.QuerySpec(subject="budgets", measure="total")
    other, which = ca.other_scope(dropped, before)
    assert which == "part" and other.category == "Venue" and other.subject == "budgets"
    # A list follow-up is open too ("tuan sau co gi den han" after a turn about Venue).
    other, which = ca.other_scope(qb.QuerySpec(subject="tasks", category="Venue", date_from="2026-12-07"), before)
    assert which == "whole" and other.category == "" and other.date_from == "2026-12-07"
    # No other reading: a part of its own, no part before, or a part the subject cannot take.
    assert ca.other_scope(qb.QuerySpec(subject="tasks", category="Catering", measure="count"), before) is None
    assert ca.other_scope(kept, {"subject": "tasks", "status": "open"}) is None
    assert ca.other_scope(qb.QuerySpec(subject="budgets", measure="total"), {"subject": "tasks", "person": "Lan"}) is None


def test_an_overview_of_a_period_from_now_keeps_the_overdue_work():
    week = qb.QuerySpec(subject="tasks", date_from="2026-12-03", date_to="2026-12-06")
    assert ca.overview_scope(week, "2026-12-03").date_from == ""          # due by Sunday, overdue included
    assert ca.overview_scope(week, "2026-12-01").date_from == "2026-12-03"  # a period still to come stays whole
    assert ca.overview_scope(week).date_from == "2026-12-03"                # no clock: as written
    late = qb.QuerySpec(subject="tasks", date_from="2026-11-30", date_to="2026-12-06", status="overdue")
    assert ca.overview_scope(late, "2026-12-03").date_from == "2026-11-30"  # only open tasks are widened


def test_a_dropped_period_is_not_put_back():
    week = {"subject": "tasks", "person": "me", "date_from": "2026-12-07", "date_to": "2026-12-13"}
    overdue = qb.QuerySpec(subject="tasks", person="me", status="overdue")
    other, which = ca.other_scope(overdue, week)          # the person was kept: the other reading is everyone
    assert which == "whole" and other.person == "" and other.date_from == ""
    assert ca.other_scope(qb.QuerySpec(subject="tasks", status="overdue"), {"subject": "tasks",
                          "date_from": "2026-12-07", "date_to": "2026-12-13"}) is None


# ---------- one person's tasks in both parts, teams of several roles, filters carried from the turn before

def test_one_persons_tasks_say_which_they_lead_and_which_they_help_on(db, values):
    out = run(db, values, subject="tasks", person="me")
    assert [r["part"] for r in out["rows"]] == ["leads", "leads", "helps", "helps"]   # led ones first
    assert sorted(r["title"] for r in out["rows"] if r["part"] == "leads") == ["Hire photographer", "Order flowers"]
    assert out["split"] == {"leads": 2, "helps": 2}
    note = ca.split_note(out["split"])
    assert "leads 2" in note and "helps on 2" in note
    # A count says both too, and one part asked for has nothing to split.
    assert run(db, values, subject="tasks", person="me", measure="count")["split"] == {"leads": 2, "helps": 2}
    assert run(db, values, subject="tasks", person="me", person_part="assignee")["split"] is None
    # "my next deadline" keeps its order: the next task, led or helped.
    nxt = run(db, values, subject="tasks", person="me", status="open", order="soonest", limit=1)
    assert "part" not in nxt["rows"][0] and nxt["split"] is None
    assert ca.split_note({"leads": 3, "helps": 0}) is None and ca.split_note(None) is None


def test_a_team_of_several_roles(db, values):
    both = run(db, values, subject="tasks", role="Bride | Planner")
    assert titles(both) == sorted(set(titles(run(db, values, subject="tasks", role="Bride"))
                                      + titles(run(db, values, subject="tasks", role="Planner"))))
    assert both["matched"]["role"] == "Bride | Planner"
    one = lambda role: len(run(db, values, subject="people", role=role)["rows"])
    assert one("Bride | Planner") == one("Bride") + one("Planner") == 2


def test_an_overview_of_a_person_is_the_work_they_lead():
    assert ca.overview_scope(qb.QuerySpec(subject="tasks", person="Nhi")).person_part == "assignee"
    helped = qb.QuerySpec(subject="tasks", person="me", person_part="collaborator")
    assert ca.overview_scope(helped).person_part == "collaborator"


def test_filters_carried_from_the_previous_turn():
    before = {"subject": "tasks", "person": "me", "date_from": "2026-12-07", "date_to": "2026-12-13",
              "priority": "high"}
    spec = qb.QuerySpec(subject="tasks", person="me", status="overdue", date_from="2026-12-07",
                        date_to="2026-12-13", priority="high", category="Venue")
    carried = ca.carried_filters(spec, before)
    assert carried == {"date_from": "2026-12-07", "date_to": "2026-12-13", "priority": "high"}  # not person
    wider = ca.without(spec, carried)
    assert (wider.date_from, wider.priority, wider.category, wider.person) == ("", "any", "Venue", "me")
    assert ca.carried_filters(spec, None) == {}


def test_an_empty_result():
    tasks = qb.QuerySpec(subject="tasks")
    count = qb.QuerySpec(subject="tasks", measure="count")
    assert ca.is_empty(tasks, {"rows": [], "note": None})
    assert ca.is_empty(count, {"rows": [{"tasks": 0, "done": None}], "note": None})
    assert not ca.is_empty(count, {"rows": [{"tasks": 3}], "note": None})
    assert not ca.is_empty(tasks, {"rows": [], "note": "No person 'Zed' in this event."})   # not found is not empty


def test_a_period_after_today_cannot_hold_overdue_tasks():
    spec = qb.QuerySpec(subject="tasks", person="me", status="overdue", date_from="2026-12-07", date_to="2026-12-13")
    fixed = ca.impossible_period(spec, "2026-12-03")
    assert fixed.date_from == "" and fixed.date_to == "" and fixed.person == "me"
    assert ca.impossible_period(spec, "2026-12-07").date_from == ""             # starting today: due today only
    assert ca.impossible_period(spec, "2026-12-08") is None                     # the window has started
    assert ca.impossible_period(spec.model_copy(update={"status": "open"}), "2026-12-03") is None
    assert ca.impossible_period(spec.model_copy(update={"date_field": "created"}), "2026-12-03") is None
