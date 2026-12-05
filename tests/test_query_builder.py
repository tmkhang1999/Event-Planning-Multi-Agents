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
    assert [r["category"] for r in run(db, values, subject="budgets", over_budget=True)["rows"]] == ["Decoration"]
    assert [r["first_name"] for r in run(db, values, subject="people", role="planners")["rows"]] == ["Khang"]
    on_task = {r["first_name"]: r["part"] for r in run(db, values, subject="people", text="Plan music")["rows"]}
    assert on_task == {"James": "assignee", "Lan Anh": "collaborator", "Khang": "collaborator"}
    assert [r["title"] for r in run(db, values, subject="milestones", order="latest", limit=1)["rows"]] == ["Wedding day"]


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


@pytest.mark.parametrize("message,mine", [
    ("T\u1eeb gi\u1edd \u0111\u1ebfn h\u00f4m \u0103n h\u1ecfi em c\u00f2n ph\u1ea3i l\u00e0m nh\u1eefng g\u00ec nh\u1ec9", True),
    ("viec cua c tu mai den het cn", True),
    ("list task decor ch\u01b0a done cho m\u00ecnh", True),
    ("M\u00ecnh c\u00f3 ph\u1ea3i tham gia vi\u1ec7c n\u00e0o b\u00ean trang tr\u00ed ko", True),
    ("anything I'm helping with that week", True),
    ("who else is working on the MC script with me", True),
    ("C\u00f3 ai ch\u01b0a ho\u00e0n th\u00e0nh \u0111\u01b0\u1ee3c vi\u1ec7c n\u00e0o t\u1eeb \u0111\u1ea7u d\u1ef1 \u00e1n kh\u00f4ng", False),
    ("cho a s\u1ed1 task done \u0111\u00fang h\u1ea1n t\u1eeb \u0111\u1ea7u d\u1ef1 \u00e1n", False),
    ("Cho ch\u1ecb xem t\u1ea5t c\u1ea3 vi\u1ec7c \u0103n h\u1ecfi \u0111ang l\u00e0m d\u1edf v\u1edbi", False),
    ("deadline cu\u1ed1i c\u00f9ng c\u1ee7a to\u00e0n b\u1ed9 task l\u00e0 ng\u00e0y n\u00e0o", False),
    ("task n\u00e0o \u0111ang in progress m\u00e0 ch\u01b0a set h\u1ea1n", False),
])
def test_asks_about_self(message, mine):
    assert ca.asks_about_self(message) is mine


def test_unasked_me_filter_is_dropped_but_a_follow_up_keeps_it():
    spec = qb.QuerySpec(subject="tasks", person="me", person_part="assignee", status="open")
    team = ca.drop_unasked_self(spec, "tu\u1ea7n sau c\u00f2n task n\u00e0o ch\u01b0a assign ko", previous_asked_self=False)
    assert team.person == "" and team.person_part == "any" and team.status == "open"
    assert ca.drop_unasked_self(spec, "L\u1ecdc c\u00e1c vi\u1ec7c ph\u1ea3i xong tr\u01b0\u1edbc 12/12 th\u00f4i nh\u00e9", previous_asked_self=True) is None
    assert ca.drop_unasked_self(qb.QuerySpec(subject="tasks", person="Lan"), "Lan lam gi", False) is None
    # The asker's own name is the same filter as "me".
    named = qb.QuerySpec(subject="tasks", person="Linh Pham Ngoc", status="open")
    assert ca.drop_unasked_self(named, "hom nay co viec gi den han k", False, asker="Linh Ph\u1ea1m Ng\u1ecdc").person == ""
    assert ca.drop_unasked_self(named, "viec cua c hom nay", False, asker="Linh Pham Ngoc") is None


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
    assert not ca.asks_about_self("\u0110\u1ebfm gi\u00fap c s\u1ed1 vi\u1ec7c ch\u01b0a xong c\u00f3 h\u1ea1n t\u1eeb gi\u1edd")
