"""Checks on a generated schedule, code-only fixes, and the revise loop for what code cannot fix.

Written before the code (test-first). Same shape as the budget loop: checks run in code, the reviser gets
the exact failures, a round is kept only if it leaves fewer issues, and what is left goes to the user.
"""
from datetime import date

import pytest

from modules.services.schedule_checks import (CHECKS, code_fixes, fix_feedback, fix_schedule, run_checks)
from modules.services.schedule_ops import DEFAULT_HEADER

TODAY = date(2026, 12, 2)
TOTAL = ["Total", "0", "", "0"]


def _good():
    head = list(DEFAULT_HEADER)
    return {"before_event_day": [head, ["Dat nha hang", "4", "8 tuan truoc", "5000000"],
                                 ["In thiep", "3", "4 tuan truoc", "2000000"], list(TOTAL)],
            "on_event_day": [head, ["Don khach", "3", "sang", "0"], list(TOTAL)],
            "after_event_day": [head, ["Thanh toan con lai", "2", "1 ngay sau", "0"], list(TOTAL)]}


def _kinds(issues):
    return sorted(i["check"] for i in issues)


def test_clean_schedule_has_no_issues():
    assert run_checks(_good(), event_date=date(2027, 4, 18), today=TODAY) == []


def test_empty_table():
    t = _good()
    t["after_event_day"] = [list(DEFAULT_HEADER), list(TOTAL)]
    issues = run_checks(t)
    assert _kinds(issues) == ["empty_table"] and issues[0]["table"] == "after_event_day"


def test_unreadable_cells_but_blank_cost_is_fine():
    t = _good()
    t["before_event_day"][1][3] = "Lien he"
    t["before_event_day"][2][1] = "nhieu"
    t["on_event_day"][1][3] = ""
    issues = run_checks(t)
    assert _kinds(issues) == ["cost_unreadable", "effort_unreadable"]
    cost = next(i for i in issues if i["check"] == "cost_unreadable")
    assert (cost["table"], cost["row_index"], cost["task"]) == ("before_event_day", 1, "Dat nha hang")


def test_deadlines_unreadable_or_on_the_wrong_side():
    t = _good()
    t["before_event_day"][1][2] = "som"
    t["before_event_day"][2][2] = "2 ngay sau"
    t["after_event_day"][1][2] = "1 tuan truoc"
    assert _kinds(run_checks(t)) == ["deadline_unreadable", "deadline_wrong_side", "deadline_wrong_side"]


def test_due_in_past_only_when_the_date_is_known():
    t = _good()
    issues = run_checks(t, event_date=date(2026, 12, 20), today=TODAY)
    assert _kinds(issues) == ["due_in_past", "due_in_past"]  # 8 and 4 weeks before 20 Dec are past
    assert "18" in issues[0]["detail"]  # days left until the event
    assert run_checks(t, event_date=None, today=TODAY) == []


def test_duplicate_task_names():
    t = _good()
    t["before_event_day"].insert(3, ["dat  nha hang", "2", "6 tuan truoc", "1000000"])
    issues = run_checks(t)
    assert _kinds(issues) == ["duplicate_task"] and issues[0]["row_index"] == 3


def test_every_check_is_listed():
    assert set(CHECKS) == {"empty_table", "cost_unreadable", "effort_unreadable", "deadline_unreadable",
                           "deadline_wrong_side", "due_in_past", "duplicate_task"}


# ---------- code-only fixes ----------

def test_code_drops_exact_duplicates_and_sorts_by_deadline():
    t = _good()
    t["before_event_day"].insert(1, ["In thiep", "3", "4 tuan truoc", "2000000"])  # exact copy, out of order
    fixed, notes = code_fixes(t)
    assert [r[0] for r in fixed["before_event_day"][1:-1]] == ["Dat nha hang", "In thiep"]
    assert any("duplicate" in n for n in notes) and any("sorted" in n for n in notes)


def test_code_does_not_sort_when_a_deadline_is_unreadable():
    t = _good()
    t["before_event_day"][1], t["before_event_day"][2] = t["before_event_day"][2], t["before_event_day"][1]
    t["before_event_day"][2][2] = "som"
    fixed, notes = code_fixes(t)
    assert [r[0] for r in fixed["before_event_day"][1:-1]] == ["In thiep", "Dat nha hang"]
    assert not any("sorted" in n for n in notes)


# ---------- revise loop ----------

class Reviser:
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def __call__(self, tables, feedback):
        self.seen.append(feedback)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _bad_deadline():
    t = _good()
    t["before_event_day"][2][2] = "som"
    return t


FIX_DEADLINE = [{"operation": "update", "table": "before_event_day", "row_index": 2,
                 "new_values": ["In thiep", "3", "4 tuan truoc", "2000000"]}]


def test_clean_schedule_skips_the_reviser():
    reviser = Reviser()
    _, report = fix_schedule(_good(), reviser, today=TODAY)
    assert report["status"] == "ok" and reviser.seen == [] and report["issues"] == []


def test_feedback_names_rows_and_dates():
    fb = fix_feedback(run_checks(_bad_deadline(), event_date=date(2027, 4, 18), today=TODAY),
                      event_date=date(2027, 4, 18), today=TODAY)
    assert fb["today"] == "2026-12-02" and fb["event_date"] == "2027-04-18" and fb["days_left"] == 137
    assert fb["issues"][0]["row_index"] == 2 and fb["issues"][0]["check"] == "deadline_unreadable"


def test_one_round_fixes_it():
    reviser = Reviser(FIX_DEADLINE)
    tables, report = fix_schedule(_bad_deadline(), reviser, today=TODAY)
    assert report["status"] == "fixed_after_revision" and report["issues"] == []
    assert tables["before_event_day"][2][2] == "4 tuan truoc"
    assert report["rounds"][0]["issues_before"] == 1 and report["rounds"][0]["issues_after"] == 0


def test_insert_fills_an_empty_table():
    t = _good()
    t["after_event_day"] = [list(DEFAULT_HEADER), list(TOTAL)]
    reviser = Reviser([{"operation": "insert", "table": "after_event_day", "row_index": -1,
                        "new_values": ["Tra do thue", "1", "1 ngay sau", "0"]}])
    tables, report = fix_schedule(t, reviser, today=TODAY)
    assert report["status"] == "fixed_after_revision" and len(tables["after_event_day"]) == 3


def test_a_round_that_does_not_reduce_issues_is_discarded():
    worse = [{"operation": "update", "table": "before_event_day", "row_index": 1,
              "new_values": ["Dat nha hang", "4", "khi nao cung duoc", "5000000"]}]
    tables, report = fix_schedule(_bad_deadline(), Reviser(worse), today=TODAY, max_rounds=2)
    assert tables["before_event_day"][1][2] == "8 tuan truoc"  # the bad round was not kept
    assert report["status"] == "issues_left" and report["rounds"][0]["accepted"] is False
    assert len(report["rounds"]) == 1
    assert report["message"].isascii() and "In thiep" in report["message"]


def test_reviser_failure_keeps_the_plan():
    tables, report = fix_schedule(_bad_deadline(), Reviser(RuntimeError("401")), today=TODAY)
    assert report["status"] == "issues_left" and any("RuntimeError" in p for p in report["problems"])
    assert tables["before_event_day"][2][2] == "som"


def test_zero_rounds_still_runs_code_fixes():
    t = _bad_deadline()
    t["on_event_day"].insert(1, ["Don khach", "3", "sang", "0"])
    tables, report = fix_schedule(t, Reviser(), today=TODAY, max_rounds=0)
    assert len(tables["on_event_day"]) == 3 and report["code_fixes"]
    assert report["status"] == "issues_left"


def test_rounds_are_traced():
    from modules.services.trace_store import default_store
    _, report = fix_schedule(_bad_deadline(), Reviser(FIX_DEADLINE), today=TODAY, trace_subject="conv-c")
    t = default_store().get(report["rounds"][0]["trace_id"])
    assert t["workflow"] == "schedule" and t["step"] == "check_revise" and t["subject_id"] == "conv-c"
    assert {c["name"] for c in t["checks"]} == set(CHECKS) and all(c["passed"] for c in t["checks"])


# ---------- LLM reviser ----------

class FakeLLM:
    def __init__(self, result):
        self.result, self.prompts = result, []

    def with_structured_output(self, schema, **kw):
        from langchain_core.runnables import RunnableLambda

        def run(prompt_value):
            self.prompts.append(prompt_value.to_string())
            return self.result
        return RunnableLambda(run)


def test_llm_fix_reviser_shows_issues_and_formats():
    from modules.services.schedule_checks import ScheduleFix, ScheduleFixEdit, llm_fix_reviser
    llm = FakeLLM(ScheduleFix(edits=[ScheduleFixEdit(reason="r", **FIX_DEADLINE[0])]))
    _, report = fix_schedule(_bad_deadline(), llm_fix_reviser(llm), today=TODAY)
    assert report["status"] == "fixed_after_revision"
    prompt = llm.prompts[0]
    assert "deadline_unreadable" in prompt and "'som'" in prompt and "[2] " in prompt
    assert "4 tuan truoc" in prompt  # the formats code can read are spelled out


def test_schedule_message_follows_the_plan_language():
    _, en = fix_schedule(_good(), Reviser([]), today=TODAY, lang="en")
    _, vi = fix_schedule(_good(), Reviser([]), today=TODAY, lang="vi")
    _, old = fix_schedule(_good(), Reviser([]), today=TODAY)
    assert en["message"] == "The schedule passed the checks."
    assert vi["message"] == "L\u1ecbch \u0111\u00e3 qua ki\u1ec3m tra." and old["message"] == "Lich da qua kiem tra."


def test_subtotal_rows_are_not_tasks():
    # gpt-6-luna wrote "Before-event total" and "Grand total" rows; counted, they put a 40,000 plan at 55,550.
    from modules.services.schedule_ops import plan_total
    t = _good()
    t["before_event_day"].insert(-1, ["Before-event total", "20 hours", "", "999"])
    t["after_event_day"].insert(-1, ["Grand total", "173 hours", "4 weeks after", "39500"])
    t["before_event_day"].insert(1, ["Chot tong ngan sach", "2", "8 tuan truoc", "0"])  # a real task
    assert plan_total(t) == plan_total(_good())
    fixed, notes = code_fixes(t)
    names = [r[0] for name in fixed for r in fixed[name]]
    assert "Before-event total" not in names and "Grand total" not in names and "Chot tong ngan sach" in names
    assert any("removed subtotal row 'Grand total'" in n for n in notes)


def test_numeric_cells_from_the_model_are_read_as_text():
    # gpt-5.4-nano wrote effort as 12, not "12"; that one cell used to fail the whole plan
    from conftest import import_graph_module
    m = import_graph_module("modules.services.graphs.event_schedule.models")
    head = ["Task", "Effort", "Deadline", "Cost"]
    t = m.ScheduleTables(before_event_day=[head, ["Venue", 12, "4 weeks before", 500.5]],
                         on_event_day=[head, ["MC", 2, None, 0]], after_event_day=[head])
    assert t.before_event_day[1] == ["Venue", "12", "4 weeks before", "500.5"]
    assert t.on_event_day[1] == ["MC", "2", "", "0"]
