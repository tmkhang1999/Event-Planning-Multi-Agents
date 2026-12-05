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
