"""Checks on a generated schedule, and the loop that sends what fails back to the model.

Order of fixes: code fixes what it can on its own (exact duplicate rows, rows out of date order); the
model is asked only about what needs judgement (an unreadable deadline, a task dated in the past, an empty
table). A round is kept only if it leaves fewer issues. What is still wrong is shown to the user, never
hidden. Same shape as budget_fit, which runs after this.
"""
import copy
import logging
import os
from datetime import date
from typing import Callable, List, Literal

from pydantic import BaseModel, Field

from modules.services.check_messages import say
from modules.services.schedule_ops import (is_subtotal_row, COST_COL, DEADLINE_COL, EFFORT_COL, TABLE_NAMES, apply_updates,
                                           recompute_totals)
from modules.services.trace_store import model_name, traced
from utils.vn_dates import due_date, parse_relative_offset
from utils.vn_parsing import normalize_text, parse_effort_hours, parse_vnd_amount

logger = logging.getLogger(__name__)

CHECKS = ("empty_table", "cost_unreadable", "effort_unreadable", "deadline_unreadable", "deadline_wrong_side",
          "due_in_past", "duplicate_task")
# Shown to the user when an issue is left; Vietnamese without diacritics.
_LABELS = {"empty_table": "bang chua co viec nao", "cost_unreadable": "chi phi khong doc duoc",
           "effort_unreadable": "thoi gian lam khong doc duoc", "deadline_unreadable": "han khong doc duoc",
           "deadline_wrong_side": "han nam sai phia so voi ngay su kien",
           "due_in_past": "han da qua", "duplicate_task": "viec bi trung"}
DEFAULT_ROUNDS, MAX_ROUNDS = 2, 5


def _key(text) -> str:
    return " ".join(normalize_text(str(text)).split())


def _shaped(tables: dict) -> dict:
    return {name: recompute_totals(tables.get(name))[0] for name in TABLE_NAMES}


def _issue(check, table, row_index=None, task=None, detail=""):
    return {"check": check, "table": table, "row_index": row_index, "task": task, "detail": detail}


def run_checks(tables: dict, *, event_date: date | None = None, today: date | None = None) -> List[dict]:
    """Every issue code can find, one per cell or row, in table and row order."""
    tables = _shaped(tables)
    today = today or date.today()
    issues = []
    for name in TABLE_NAMES:
        rows = tables[name][1:-1]
        if not rows:
            issues.append(_issue("empty_table", name, detail=f"{name} has no tasks"))
            continue
        seen = {}
        for i, row in enumerate(rows, start=1):
            task = row[0]
            cost, effort, deadline = row[COST_COL], row[EFFORT_COL], row[DEADLINE_COL]
            if str(cost).strip() and parse_vnd_amount(cost) is None:
                issues.append(_issue("cost_unreadable", name, i, task, f"cost '{cost}' is not a number"))
            if str(effort).strip() and parse_effort_hours(effort) is None:
                issues.append(_issue("effort_unreadable", name, i, task, f"effort '{effort}' is not a duration"))
            offset = parse_relative_offset(deadline)
            if name != "on_event_day":  # day-of rows may give only a clock time
                if offset is None:
                    issues.append(_issue("deadline_unreadable", name, i, task, f"deadline '{deadline}' cannot be read"))
                elif (name == "before_event_day" and offset > 0) or (name == "after_event_day" and offset < 0):
                    side = "after" if offset > 0 else "before"
                    issues.append(_issue("deadline_wrong_side", name, i, task,
                                         f"deadline '{deadline}' is {side} the event, but the task is in {name}"))
            if offset is not None and event_date is not None:
                due = due_date(event_date, offset)
                if due < today:
                    issues.append(_issue("due_in_past", name, i, task,
                                         f"due {due.isoformat()} is before today {today.isoformat()}; "
                                         f"{(event_date - today).days} days left until the event"))
            k = _key(task)
            if k in seen:
                issues.append(_issue("duplicate_task", name, i, task, f"same task as row [{seen[k]}]"))
            else:
                seen[k] = i
    return issues


def code_fixes(tables: dict) -> tuple[dict, List[str]]:
    """Fixes that need no judgement: drop subtotal and exact duplicate rows, sort before/after by deadline."""
    tables = _shaped(tables)
    notes = []
    for name in TABLE_NAMES:
        head, rows, total = tables[name][0], tables[name][1:-1], tables[name][-1]
        kept, seen = [], set()
        for row in rows:
            if is_subtotal_row(row):
                notes.append(f"{name}: removed subtotal row '{row[0]}'")
                continue
            k = tuple(_key(c) for c in row)
            if k in seen:
                notes.append(f"{name}: removed duplicate row '{row[0]}'")
                continue
            seen.add(k)
            kept.append(row)
        if name != "on_event_day":
            offsets = [parse_relative_offset(r[DEADLINE_COL]) for r in kept]
            if kept and None not in offsets:  # a row with no readable deadline has no place in the order
                ordered = [r for _, r in sorted(zip(offsets, kept), key=lambda p: p[0])]
                if ordered != kept:
                    notes.append(f"{name}: sorted by deadline")
                    kept = ordered
        tables[name] = recompute_totals([head, *kept, total])[0]
    return tables, notes


def fix_feedback(issues: List[dict], *, event_date: date | None, today: date | None) -> dict:
    today = today or date.today()
    return {"today": today.isoformat(), "event_date": event_date.isoformat() if event_date else None,
            "days_left": (event_date - today).days if event_date else None, "issues": issues}


def rounds_from_env() -> int:
    raw = os.getenv("PLANZ_CHECK_ROUNDS")
    if raw is None:
        return DEFAULT_ROUNDS
    try:
        return min(max(int(raw), 0), MAX_ROUNDS)
    except ValueError:
        logger.warning("PLANZ_CHECK_ROUNDS=%r is not an integer; using %s", raw, DEFAULT_ROUNDS)
        return DEFAULT_ROUNDS


def _describe(issue: dict) -> str:
    where = issue["task"] or issue["table"]
    return f"{where}: {_LABELS[issue['check']]}"


def fix_schedule(tables: dict, revise: Callable[[dict, dict], list], *, event_date: date | None = None,
                 today: date | None = None, max_rounds: int | None = None,
                 trace_subject: str | None = None, lang: str | None = None) -> tuple[dict, dict]:
    """Code fixes first, then up to max_rounds of model revisions. Returns (tables, report).

    report["message"] is in lang ('en' or 'vi'; unaccented Vietnamese when unknown)."""
    max_rounds = rounds_from_env() if max_rounds is None else max_rounds
    today = today or date.today()
    tables, notes = code_fixes(tables)
    issues = run_checks(tables, event_date=event_date, today=today)
    report = {"status": "ok", "issues": issues, "code_fixes": notes, "rounds": [], "problems": [], "message": ""}

    for n in range(1, max_rounds + 1):
        if not issues:
            break
        feedback = fix_feedback(issues, event_date=event_date, today=today)
        try:
            with traced("schedule", "check_revise", feedback, subject_id=trace_subject,
                        model=getattr(revise, "model", None), prompt=getattr(revise, "prompt", None)) as span:
                edits = revise(copy.deepcopy(tables), feedback) or []
                new_tables, problems = apply_updates(tables, edits)
                new_tables, more_notes = code_fixes(new_tables)
                new_issues = run_checks(new_tables, event_date=event_date, today=today)
                accepted = len(new_issues) < len(issues)
                span.output = {"edits": edits, "problems": problems, "issues_after": new_issues}
                for check in CHECKS:
                    left = [i for i in new_issues if i["check"] == check]
                    span.check(check, not left, "; ".join(i["detail"] for i in left) or None)
        except Exception as e:
            logger.error("Schedule fix round %s failed: %s", n, e)
            report["problems"].append(f"round {n}: reviser failed ({type(e).__name__}: {e}); plan kept as is")
            break
        report["rounds"].append({"round": n, "issues_before": len(issues), "issues_after": len(new_issues),
                                 "edits": len(edits), "accepted": accepted, "problems": problems,
                                 "trace_id": span.id})
        if not accepted:
            report["problems"].append(f"round {n}: the revision did not reduce the issues, discarded")
            break
        tables, issues = new_tables, new_issues
        report["code_fixes"].extend(more_notes)

    report["issues"] = issues
    kept = sum(r["accepted"] for r in report["rounds"])
    if not issues:
        report["status"] = "fixed_after_revision" if kept else "ok"
        report["message"] = (say("schedule_ok_after", lang, "vi_ascii", kept=kept) if kept
                             else say("schedule_ok", lang, "vi_ascii"))
    else:
        report["status"] = "issues_left"
        report["message"] = say("schedule_issues_left", lang, "vi_ascii", n=len(issues), kept=kept,
                                details="; ".join(_describe(i) for i in issues[:10]))
    return tables, report


# ---------- LLM reviser ----------

class ScheduleFixEdit(BaseModel):
    operation: Literal["update", "insert", "delete"]
    table: Literal["before_event_day", "on_event_day", "after_event_day"]
    row_index: int = Field(description="Index shown in [brackets]; -1 with insert appends a task. Never the "
                                       "header [0] or the Total row.")
    new_values: List[str] = Field(default_factory=list,
                                  description="['Task', 'Effort', 'Deadline', 'Cost'] for update and insert.")
    reason: str = Field(description="Which issue this edit fixes.")


class ScheduleFix(BaseModel):
    edits: List[ScheduleFixEdit]


CHECK_FIX_PROMPT = """You are fixing an event schedule. Code checked it and found the issues below; they are
exact. Fix each one with the fewest edits. Do not change anything that is not part of an issue.

Today: {today}. Event date: {event_date}. Days left until the event: {days_left}.

Issues (check | table [row] task: detail):
{issues}

Formats code can read:
- Deadline: a number, a unit and a side, e.g. '4 tuan truoc', '10 ngay truoc', '1 ngay sau',
  '2 weeks before', '1 day after'. Units: ngay/day, tuan/week, thang/month. Rows in on_event_day may use a
  clock time instead.
- Effort: hours as a number, e.g. '8'.
- Cost: a plain number in the budget's currency, e.g. '15000000'; '0' when it costs nothing.

Rules:
- A task dated in the past: move it to a realistic deadline within the days left, or delete it if it no longer
  makes sense. Do not move it past the event.
- An empty table: insert the few tasks it clearly needs, using 'insert' with row index -1.
- Duplicates: delete the extra row.
- Never edit row [0] or the Total row. Keep costs unless the issue is about a cost.

Schedule (row index in [brackets]):
Before the event day:
{before_event_day}
On the event day:
{on_event_day}
After the event day:
{after_event_day}
"""


def _numbered(table) -> str:
    return "\n".join(f"[{i}] {row}" for i, row in enumerate(table or []))


def llm_fix_reviser(llm) -> Callable[[dict, dict], list]:
    """A reviser for fix_schedule backed by a chat model with structured output."""
    from langchain_core.prompts import ChatPromptTemplate
    chain = ChatPromptTemplate.from_messages([("system", CHECK_FIX_PROMPT)]) | \
        llm.with_structured_output(ScheduleFix)

    def revise(tables: dict, feedback: dict) -> list:
        issues = "\n".join(f"- {i['check']} | {i['table']} [{i['row_index'] if i['row_index'] is not None else '-'}]"
                           f" {i['task'] or ''}: {i['detail']}" for i in feedback["issues"])
        result = chain.invoke({"today": feedback["today"], "event_date": feedback["event_date"] or "unknown",
                               "days_left": feedback["days_left"] if feedback["days_left"] is not None else "unknown",
                               "issues": issues, **{name: _numbered(tables.get(name)) for name in TABLE_NAMES}})
        for e in result.edits:
            logger.info("Schedule fix %s %s[%s]: %s", e.operation, e.table, e.row_index, e.reason)
        return [e.model_dump(exclude={"reason"}) for e in result.edits]
    revise.model = model_name(llm)
    revise.prompt = CHECK_FIX_PROMPT
    return revise
