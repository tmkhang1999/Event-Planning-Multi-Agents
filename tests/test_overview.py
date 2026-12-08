"""Event overview: the numbers of the fake event, worked out by hand from tests/fake_planz.py.

NOW() is 2026-12-03 12:00. Project 7 has six live tasks (task 5 is deleted): 1 Book venue (to do, due 2020,
Lan Anh), 2 Print invitations (in progress, due 2099, Minh), 3 Order flowers (done, Khang), 4 Hire photographer
(in progress, due 2020, Khang), 6 Plan music (to do, due 2099, James), 7 Pay venue deposit (done four days
after its 2020 deadline, Minh). Project 8 is someone else's and must never be counted.
"""
import datetime as dt
import logging
import sqlite3

import pytest

from conftest import import_graph_module
from fake_planz import OTHER_PROJECT, PROJECT, make_fake_db

ov = import_graph_module("modules.services.graphs.event_database.overview")

# More of project 7, for the parts the seed leaves empty. Columns as in fake_planz.SCHEMA.
EXTRA = """
INSERT INTO planz_milestones VALUES (4, 7, 'Save the date', '2026-11-20', 0), (5, 7, 'Dropped', '2026-11-01', 1),
  (6, 7, 'Tasting', '2026-12-12', 0);
INSERT INTO planz_tasks VALUES
  (20, 7, 'Send save-the-date', NULL, '2026-12-05 00:00:00', 0, NULL, 1, NULL, 0, 1, 1, 2, 0, '2026-11-20'),
  (21, 7, 'Choose rings', NULL, NULL, 2, NULL, 1, NULL, 0, 2, 1, 2, 0, '2026-11-21'),
  (22, 7, 'Confirm guest list', NULL, '2026-12-10 00:00:00', 1, NULL, 2, NULL, 0, 6, 1, 3, 0, '2026-11-22'),
  (23, 7, 'Book makeup', NULL, '2026-12-11 00:00:00', 1, NULL, 1, NULL, 0, 6, 1, 1, 0, '2026-11-23'),
  (24, 7, 'Evening call', NULL, '2026-12-03 18:00:00', 5, NULL, 1, NULL, 0, 2, 1, 2, 0, '2026-11-24'),
  (25, 7, 'Lunch order', NULL, '2026-12-03 09:00:00', 5, NULL, 1, NULL, 0, 2, 1, 2, 0, '2026-11-25'),
  (26, 7, 'Design card', NULL, '2026-11-18 00:00:00', 3, NULL, 2, NULL, 0, 4, 1, 2, 0, '2026-11-10'),
  (27, 7, 'Pick menu', NULL, '2026-11-25 00:00:00', 1, NULL, 3, '2026-11-24 00:00:00', 0, 6, 1, 2, 0, '2026-11-11'),
  (28, 7, 'Dropped idea', NULL, '2026-11-01 00:00:00', 0, NULL, 1, NULL, 1, 5, 1, 2, 0, '2026-10-20');
"""


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return make_fake_db(tmp_path_factory.mktemp("overview") / "planz.sqlite")


@pytest.fixture(scope="module")
def seed(db):
    return ov.event_overview(db, PROJECT)


@pytest.fixture(scope="module")
def more(tmp_path_factory):
    path = tmp_path_factory.mktemp("overview_more") / "planz.sqlite"
    db = make_fake_db(path)
    con = sqlite3.connect(str(path))
    con.executescript(EXTRA)
    con.commit()
    con.close()
    return ov.event_overview(db, PROJECT)


def titles(part):
    return [r["title"] for r in part["rows"]]


# ---------- the seed event ----------

def test_clock_and_event(seed):
    assert seed["today"] == "2026-12-03" and seed["errors"] == {}
    # 2026-12-03 to 2027-04-18: 28 days left in December, then 31 + 28 + 31 + 18
    assert seed["event"] == {"title": "Dam cuoi Lan Anh & Minh", "start_date": "2026-10-01",
                             "end_date": "2027-04-18", "days_left": 136}


def test_task_counts(seed):
    assert seed["tasks"] == {"total": 6, "todo": 2, "in_progress": 2, "done": 2, "open": 4,
                             "overdue": 2,     # Book venue, Hire photographer
                             "done_late": 1,   # Pay venue deposit
                             "late": 3, "percent_done": 33.3}


def test_overdue_tasks_oldest_first_with_assignee_and_deadline(seed):
    assert seed["overdue"]["count"] == 2
    first, second = seed["overdue"]["rows"]
    assert (first["title"], first["deadline"], first["assignee"]) == ("Book venue", "2020-01-10", "Lan Anh Nguyen")
    assert (second["title"], second["deadline"], second["assignee"]) == ("Hire photographer", "2020-02-01", "Khang Pham")
    assert first["days_left"] == -(dt.date(2026, 12, 3) - dt.date(2020, 1, 10)).days == -2519
    assert (first["status"], second["status"], first["milestone"]) == ("to do", "in progress", "Engagement")


def test_nothing_due_soon_or_missing_in_the_seed(seed):
    assert seed["due_soon"] == {"days": 7, "until": "2026-12-10", "count": 0, "rows": []}
    assert seed["no_assignee"] == {"count": 0, "rows": []} and seed["no_deadline"] == {"count": 0, "rows": []}


def test_open_and_overdue_per_person(seed):
    # most overdue first, then most open, then by name
    assert seed["people"] == [
        {"person": "Khang Pham", "tasks": 2, "open": 1, "overdue": 1, "due_soon": 0},
        {"person": "Lan Anh Nguyen", "tasks": 1, "open": 1, "overdue": 1, "due_soon": 0},
        {"person": "James Nguyen", "tasks": 1, "open": 1, "overdue": 0, "due_soon": 0},
        {"person": "Minh Tran", "tasks": 2, "open": 1, "overdue": 0, "due_soon": 0},
    ]
    # Hoa Le only has a task in project 8; Lan Anh's late 'Secret task' there is not counted here
    assert "Hoa Le" not in [r["person"] for r in seed["people"]]


def test_next_milestones_with_progress(seed):
    assert seed["milestones"]["total"] == 2 and seed["milestones"]["past_open"] == []
    assert seed["milestones"]["next"] == [
        {"title": "Engagement", "due_date": "2027-01-10", "days_left": 38, "tasks": 2, "done": 1, "open": 1,
         "overdue": 1, "percent_done": 50.0},
        # the deleted task 5 is on this milestone and is not counted
        {"title": "Wedding day", "due_date": "2027-04-18", "days_left": 136, "tasks": 4, "done": 1, "open": 3,
         "overdue": 1, "percent_done": 25.0},
    ]


def test_budget_totals_and_categories_over(seed):
    budget = seed["budget"]
    assert (budget["total_budget"], budget["total_spent"], budget["remaining"]) == (200000000, 57000000, 143000000)
    assert budget["percent_spent"] == 28.5 and budget["currency"] == "VND" and budget["categories"] == 3
    assert budget["over"] == [{"category": "Decoration", "budget": 20000000, "spent": 25000000, "over_by": 5000000}]


def test_largest_recent_expenses(seed):
    # the last 30 days start on 2026-11-03: the venue deposit of 2026-10-01 is outside
    assert seed["expenses"] == {"days": 30, "since": "2026-11-03", "count": 2, "total": 27000000, "largest": [
        {"title": "Flowers", "amount": 25000000, "date": "2026-11-20", "category": "Decoration"},
        {"title": "Menu tasting", "amount": 2000000, "date": "2026-11-15", "category": "Catering"}]}


def test_other_project_is_its_own_overview(db):
    other = ov.event_overview(db, OTHER_PROJECT)
    assert other["tasks"]["total"] == 2 and other["tasks"]["overdue"] == 1
    assert titles(other["overdue"]) == ["Secret task"]
    assert other["budget"]["total_budget"] == 5000000 and other["budget"]["total_spent"] == 1000
    assert other["budget"]["currency"] == "$"  # no currency row for project 8: the app-wide setting


def test_unknown_project_reports_the_missing_part(db, caplog):
    with caplog.at_level(logging.WARNING):
        out = ov.event_overview(db, 999)
    assert "event" not in out and "no project with id 999" in out["errors"]["event"]
    assert out["tasks"]["total"] == 0 and out["tasks"]["percent_done"] == 0
    assert out["budget"]["percent_spent"] is None and ov.attention_points(out) == []
    assert "part 'event' failed" in caplog.text


# ---------- the event with more rows ----------

def test_more_task_counts(more):
    # live tasks: the six of the seed and 20-27 (28 is deleted)
    assert more["tasks"]["total"] == 14
    assert (more["tasks"]["todo"], more["tasks"]["in_progress"], more["tasks"]["done"]) == (7, 4, 3)
    assert more["tasks"]["open"] == 11
    assert more["tasks"]["overdue"] == 4 and more["tasks"]["done_late"] == 1 and more["tasks"]["late"] == 5


def test_overdue_uses_the_clock_not_only_the_date(more):
    # 'Lunch order' was due today at 09:00 (overdue at noon); 'Evening call' is due today at 18:00 (not yet)
    assert titles(more["overdue"]) == ["Book venue", "Hire photographer", "Design card", "Lunch order"]
    assert [r["days_left"] for r in more["overdue"]["rows"]] == [-2519, -2497, -15, 0]


def test_due_in_the_next_seven_days(more):
    # until 2026-12-10 inclusive; 'Book makeup' on the 11th is outside
    assert more["due_soon"]["count"] == 3
    assert titles(more["due_soon"]) == ["Evening call", "Send save-the-date", "Confirm guest list"]
    assert [r["deadline"] for r in more["due_soon"]["rows"]] == ["2026-12-03", "2026-12-05", "2026-12-10"]
    assert [r["assignee"] for r in more["due_soon"]["rows"]] == ["Khang Pham", None, "Lan Anh Nguyen"]


def test_open_tasks_without_assignee_or_deadline(more):
    assert more["no_assignee"]["count"] == 1 and titles(more["no_assignee"]) == ["Send save-the-date"]
    assert more["no_deadline"]["count"] == 1 and titles(more["no_deadline"]) == ["Choose rings"]
    assert "days_left" not in more["no_deadline"]["rows"][0]


def test_more_people(more):
    assert more["people"] == [
        {"person": "Khang Pham", "tasks": 4, "open": 3, "overdue": 2, "due_soon": 1},
        {"person": "Lan Anh Nguyen", "tasks": 4, "open": 3, "overdue": 1, "due_soon": 1},
        {"person": "James Nguyen", "tasks": 2, "open": 2, "overdue": 1, "due_soon": 0},
        {"person": "Minh Tran", "tasks": 3, "open": 2, "overdue": 0, "due_soon": 0},
    ]


def test_more_milestones(more):
    assert more["milestones"]["total"] == 4  # 'Dropped' is deleted
    assert more["milestones"]["past_open"] == [
        {"title": "Save the date", "due_date": "2026-11-20", "days_left": -13, "tasks": 1, "done": 0, "open": 1,
         "overdue": 1, "percent_done": 0.0}]
    assert more["milestones"]["next"] == [
        {"title": "Tasting", "due_date": "2026-12-12", "days_left": 9, "tasks": 3, "done": 1, "open": 2,
         "overdue": 0, "percent_done": 33.3},
        {"title": "Engagement", "due_date": "2027-01-10", "days_left": 38, "tasks": 3, "done": 1, "open": 2,
         "overdue": 1, "percent_done": 33.3}]


# ---------- a failing query ----------

class Broken:
    """The database with every query on one table failing."""

    def __init__(self, db, table):
        self.db, self.table = db, table

    def _execute(self, sql, **kwargs):
        if self.table in sql:
            raise RuntimeError(f"{self.table} is locked")
        return self.db._execute(sql, **kwargs)


def test_a_failing_query_loses_only_its_part(db, seed, caplog):
    with caplog.at_level(logging.WARNING):
        out = ov.event_overview(Broken(db, "planz_expenses"), PROJECT)
    assert sorted(out["errors"]) == ["budget", "expenses"]
    assert "RuntimeError: planz_expenses is locked" in out["errors"]["budget"]
    assert "budget" not in out and "expenses" not in out
    for part in ("event", "tasks", "overdue", "due_soon", "no_assignee", "no_deadline", "people", "milestones"):
        assert out[part] == seed[part]
    assert "part 'budget' failed for project 7" in caplog.text
    assert [p["kind"] for p in ov.attention_points(out)] == ["overdue_tasks", "person_overdue"]


def test_every_part_can_fail(db):
    out = ov.event_overview(Broken(db, "planz_"), PROJECT)
    assert set(out) == {"today", "project_id", "errors"} and len(out["errors"]) == 10
    assert ov.attention_points(out) == []


# ---------- attention points ----------

def test_attention_points_of_the_seed(seed):
    points = ov.attention_points(seed)
    assert [p["kind"] for p in points] == ["overdue_tasks", "person_overdue", "over_budget"]
    assert points[0]["fact"] == ("2 open tasks are past the deadline; the oldest is 'Book venue', due 2020-01-10"
                                 " (2519 days ago), assigned to Lan Anh Nguyen.")
    assert points[0]["numbers"] == {"overdue": 2} and points[0]["rows"] == seed["overdue"]["rows"]
    assert points[1]["fact"] == ("Khang Pham has 1 overdue task of 1 open; Lan Anh Nguyen has 1 overdue task"
                                 " of 1 open.")
    assert [r["person"] for r in points[1]["rows"]] == ["Khang Pham", "Lan Anh Nguyen"]
    assert points[2]["fact"] == ("1 budget category is over plan: 'Decoration' by 5,000,000 VND"
                                 " (spent 25,000,000 VND of 20,000,000 VND).")
    assert points[2]["numbers"] == {"categories_over": 1, "over_by": 5000000}


def test_attention_points_most_urgent_first(more):
    points = ov.attention_points(more)
    assert [p["kind"] for p in points] == ["overdue_tasks", "person_overdue", "milestone_past_open", "over_budget",
                                           "milestone_next", "due_soon", "no_assignee", "no_deadline"]
    facts = {p["kind"]: p["fact"] for p in points}
    assert facts["milestone_past_open"] == ("Milestone 'Save the date' was due 2026-11-20 (13 days ago) and still"
                                            " has 1 of 1 task open.")
    assert facts["milestone_next"] == ("The next milestone, 'Tasting', is due 2026-12-12 (in 9 days): 1 of 3 tasks"
                                       " done, 2 open, 0 of them overdue.")
    assert facts["due_soon"] == ("3 open tasks are due in the next 7 days (by 2026-12-10); the first is"
                                 " 'Evening call' on 2026-12-03, assigned to Khang Pham.")
    assert facts["no_assignee"] == "1 open task has nobody assigned."
    assert facts["no_deadline"] == "1 open task has no deadline."
    assert facts["person_overdue"].startswith("Khang Pham has 2 overdue tasks of 3 open; ")


def test_every_number_in_a_fact_is_in_the_overview(more):
    """A fact only repeats values the overview holds: its digits are found in its numbers or its rows."""
    import re
    for p in ov.attention_points(more):
        known = re.sub(r"[,\s]", "", repr(p["numbers"]) + repr(p["rows"]) + repr(more["due_soon"]))
        for number in re.findall(r"\d[\d,]*", p["fact"]):
            assert number.replace(",", "") in known, (p["kind"], number)


def test_budget_points_from_plain_numbers():
    budget = {"total_budget": 100, "total_spent": 130, "remaining": -30, "percent_spent": 130.0, "currency": "VND",
              "categories": 1, "over": []}
    points = ov.attention_points({"budget": budget})
    assert [p["kind"] for p in points] == ["budget_overspent"]
    assert points[0]["fact"] == "The event has spent 130 VND against a total budget of 100 VND: 30 VND over."
    nearly = {**budget, "total_spent": 92, "remaining": 8, "percent_spent": 92.0}
    points = ov.attention_points({"budget": nearly})
    assert [p["kind"] for p in points] == ["budget_nearly_spent"]
    assert points[0]["fact"] == "92.0% of the total budget is spent: 92 VND of 100 VND, 8 VND left."
    assert ov.attention_points({"budget": {**budget, "total_spent": 50, "remaining": 50, "percent_spent": 50.0}}) == []


def test_a_far_milestone_and_a_quiet_event_raise_nothing(seed):
    # the seed's next milestone is 38 days away: not an attention point on its own
    assert "milestone_next" not in [p["kind"] for p in ov.attention_points(seed)]
    assert ov.attention_points({}) == []
    assert ov.attention_points({"overdue": {"count": 0, "rows": []}, "people": [], "errors": {}}) == []


def test_part_figures_add_progress_budget_and_milestone(db):
    counts = [{"status": "done", "tasks": 3, "done": 3}, {"status": "to do", "tasks": 1, "done": 0}]
    got = ov.part_figures(db, PROJECT, dt.date(2026, 12, 3), {"category": "Venue", "milestone": "Engagement"}, counts)
    assert got["progress"] == {"total": 4, "done": 3, "open": 1, "percent_done": 75.0}
    assert got["part_budget"] == {"category": "Venue", "budget": 100000000, "spent": 30000000, "remaining": 70000000,
                                  "percent_spent": 30.0, "currency": "VND"}
    assert got["part_milestone"] == {"title": "Engagement", "due_date": "2027-01-10", "days_left": 38}
    # A name the data does not have, and no counts: nothing is added, nothing fails.
    assert ov.part_figures(db, PROJECT, dt.date(2026, 12, 3), {"category": "Nope", "milestone": "Nope"}, None) == {}


def test_status_line_of_a_part_in_vietnamese():
    figures = {"scope": {"category": "Qu\u00e0 t\u1eb7ng"}, "tasks": {"open": 4, "overdue": 1},
               "progress": {"total": 10, "done": 6, "open": 4, "percent_done": 60.0},
               "part_budget": {"category": "Qu\u00e0 t\u1eb7ng", "budget": 1000, "spent": 1500, "remaining": -500,
                               "percent_spent": 150.0, "currency": "VND"},
               "part_milestone": {"title": "Gala", "due_date": "2026-11-30", "days_left": -3}}
    line = ov.status_line(figures, "vi")
    assert line.startswith("H\u1ea1ng m\u1ee5c Qu\u00e0 t\u1eb7ng: 6/10 vi\u1ec7c \u0111\u00e3 xong (60%), 4 vi\u1ec7c")
    assert "v\u01b0\u1ee3t 500 VND" in line                       # over budget says by how much
    assert "\u0111\u00e3 qua 3 ng\u00e0y" in line                 # a milestone already past
    # Without the count by status, the open tasks are still given.
    assert ov.status_line({"scope": {"person": "the user asking"}, "tasks": {"open": 2, "overdue": 0}}, "en") == \
        "Your tasks: 2 open, 0 overdue."


def test_people_ranked_for_chasing_and_for_workload():
    people = [{"person": "A", "tasks": 5, "open": 5, "overdue": 0, "due_soon": 1},
              {"person": "B", "tasks": 3, "open": 3, "overdue": 2, "due_soon": 1},
              {"person": "C", "tasks": 9, "open": 9, "overdue": 1, "due_soon": 2},
              {"person": "D", "tasks": 2, "open": 2, "overdue": 0, "due_soon": 1},
              {"person": "E", "tasks": 1, "open": 1, "overdue": 0, "due_soon": 0}]
    chase = ov.ranking_point({"people": people, "due_soon": {"days": 7}}, "chase")
    # B and C have 3 each (B more overdue first); A and D tie at 1 and both stay; E has nothing to chase.
    assert [r["person"] for r in chase["rows"]] == ["B", "C", "A", "D"]
    load = ov.ranking_point({"people": people}, "workload")
    assert [r["person"] for r in load["rows"]] == ["C", "A", "B"]
    assert "5 people have open tasks, 20 open tasks in all" in load["fact"]
    assert ov.ranking_point({"people": []}, "chase")["fact"].startswith("Nobody")
    assert ov.attention_points({"people": people}, "workload")[0]["kind"] == "workload"
    assert ov.ranking_line(load, "en") == "Most open tasks: C 9 (1 overdue); A 5 (0 overdue); B 3 (2 overdue)."
    assert ov.ranking_line(chase, "vi").startswith("N\u00ean gi\u1ee5c tr\u01b0\u1edbc (vi\u1ec7c tr\u1ec5 h\u1ea1n ho\u1eb7c")
    assert ov.ranking_line({"kind": "overdue_tasks", "rows": people}, "en") == ""


@pytest.mark.parametrize("message, verdict, focus", [
    ("YEP \u0111ang on track ko", True, None),
    ("co kip ko a", True, None),
    ("gio tong the dang on ko em", True, None),
    ("are we going to make it?", True, None),
    ("T\u1eeb gi\u1edd \u0111\u1ebfn cu\u1ed1i tu\u1ea7n anh n\u00ean gi\u1ee5c b\u00ean n\u00e0o tr\u01b0\u1edbc", False, "chase"),
    ("C\u00f3 ai \u0111ang \u00f4m nhi\u1ec1u vi\u1ec7c qu\u00e1 ko", False, "workload"),
    ("who is busiest right now", False, "workload"),
    ("t\u00ecnh h\u00ecnh chung sao r\u1ed3i", False, None),
    ("nh\u1ea1c n\u1ec1n sao r\u1ed3i", False, None),
    ("remind me what size the main screen ended up being", False, None),
    ("Ai \u0111ang c\u00f3 nhi\u1ec1u vi\u1ec7c qu\u00e1 h\u1ea1n ch\u01b0a x\u1eed l\u00fd xong nh\u1ea5t", False, None),
])
def test_what_an_overview_question_asks_for(message, verdict, focus):
    assert ov.asks_verdict(message) is verdict
    assert ov.advice_focus(message) == focus
