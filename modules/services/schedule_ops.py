"""Plain-code operations on schedule tables: totals, typed edits and the budget check.

Kept free of LLM and network imports so tests can run them directly. A table is a list of rows:
row 0 is the header, the last row is "Total", and each row is [task, effort, deadline, cost].
"""
import logging
import re
import os
from datetime import date

from modules.services.check_messages import say
from utils.vn_dates import parse_event_dates, parse_relative_offset, due_date
from utils.vn_parsing import parse_vnd_amount, parse_vnd_range, parse_budget_range, parse_effort_hours, format_amount, normalize_text

logger = logging.getLogger(__name__)

TABLE_NAMES = ("before_event_day", "on_event_day", "after_event_day")
DEFAULT_HEADER = ["Stages", "Effort (hours)", "Duration", "Cost"]
EFFORT_COL, DEADLINE_COL, COST_COL = 1, 2, 3
_DATE_KEYS = ("deadline", "date", "event date", "ngay", "ngay to chuc", "thoi gian")
_TOTAL_LABELS = {"total", "totals", "tong", "tong cong"}
# Below this share of the budget a plan is flagged: it usually means tasks were left at 0, not a frugal plan.
DEFAULT_UNDER_BUDGET_SHARE = 0.3


def _is_total_row(row) -> bool:
    if not row:
        return False
    return normalize_text(row[0]) in _TOTAL_LABELS


# Subtotal rows the model writes among the tasks ("Before-event total", "Grand total", "Tong cong"). They are
# not tasks: counted, they doubled a plan's total and were offered as cuts. "Chot tong ngan sach" stays a task.
_SUBTOTAL = re.compile(r"^(grand |sub ?)?totals?\b|\b(sub ?)?totals?$|^tong cong\b|^tong( chi phi)?$")


def is_subtotal_row(row) -> bool:
    return bool(row) and bool(_SUBTOTAL.search(normalize_text(row[0]).strip()))


def _pad(row, width=4):
    row = [("" if v is None else str(v)) for v in row]
    return row + [""] * (width - len(row)) if len(row) < width else row


def ensure_shape(table) -> list:
    """Make sure a table has a header and a Total row; never raises."""
    table = [list(r) for r in (table or [])]
    if not table:
        table = [list(DEFAULT_HEADER)]
    if len(table) == 1 or not _is_total_row(table[-1]):
        table.append(["Total", "0", "", "0"])
    for i in range(1, len(table)):
        table[i] = _pad(table[i])
    return table


def recompute_totals(table) -> tuple[list, list[str]]:
    """Rewrite the Total row from the task rows. Returns (table, problems).

    Cells that cannot be read are skipped and named in problems, so the caller can show them
    instead of failing the whole request.
    """
    table = ensure_shape(table)
    cost_sum, effort_sum, problems = 0.0, 0.0, []
    for i, row in enumerate(table[1:-1], start=1):
        if is_subtotal_row(row):
            continue  # code_fixes removes it; until then it must not count twice
        cost = parse_vnd_amount(row[COST_COL])
        if cost is None:
            if str(row[COST_COL]).strip():
                problems.append(f"row {i} '{row[0]}': cost '{row[COST_COL]}' is not a number, left out of total")
        else:
            cost_sum += cost
        effort = parse_effort_hours(row[EFFORT_COL])
        if effort is None:
            if str(row[EFFORT_COL]).strip():
                problems.append(f"row {i} '{row[0]}': effort '{row[EFFORT_COL]}' is not a duration, left out of total")
        else:
            effort_sum += effort
    table[-1][COST_COL] = format_amount(cost_sum)
    table[-1][EFFORT_COL] = format_amount(effort_sum)
    for p in problems:
        logger.warning("recompute_totals: %s", p)
    return table, problems


def plan_total(tables: dict) -> float:
    """Sum of the Total rows of all three tables, recomputed from the task rows."""
    total = 0.0
    for name in TABLE_NAMES:
        table, _ = recompute_totals(tables.get(name))
        total += parse_vnd_amount(table[-1][COST_COL]) or 0.0
    return total


def _get(update, key):
    return update.get(key) if isinstance(update, dict) else getattr(update, key, None)


def apply_updates(tables: dict, updates) -> tuple[dict, list[str]]:
    """Apply typed edits (update / insert / delete) and recompute totals.

    Index rules: 0 is the header and the last row is Total; both are protected because totals are
    computed in code. Negative indexes count from the end of the task rows, so insert at -1 appends
    a task just above Total, and update or delete at -1 targets the last task.
    Returns (tables, problems); a rejected edit is skipped with its reason, never raised.
    """
    tables = {name: ensure_shape(tables.get(name)) for name in TABLE_NAMES}
    problems = []
    for update in updates or []:
        op, name = _get(update, "operation"), _get(update, "table")
        idx, values = _get(update, "row_index"), _get(update, "new_values")
        if name not in tables:
            problems.append(f"unknown table '{name}', edit skipped")
            continue
        table = tables[name]
        n_tasks = len(table) - 2
        if not isinstance(idx, int):
            problems.append(f"{op} on {name}: row index '{idx}' is not an integer, edit skipped")
            continue

        if op == "insert":
            # Valid positions are 1..n_tasks+1 (just above Total); -1 means append.
            pos = n_tasks + 2 + idx if idx < 0 else idx
            if not 1 <= pos <= n_tasks + 1:
                problems.append(f"insert on {name}: row index {idx} is outside 1..{n_tasks + 1}, edit skipped")
                continue
            if not values or not str(values[0]).strip():
                problems.append(f"insert on {name}: empty task name, edit skipped")
                continue
            table.insert(pos, _pad(values))
        elif op in ("update", "delete"):
            pos = n_tasks + 1 + idx if idx < 0 else idx
            if not 1 <= pos <= n_tasks:
                problems.append(f"{op} on {name}: row index {idx} is not a task row (1..{n_tasks}), edit skipped")
                continue
            if op == "delete":
                table.pop(pos)
            elif not values:
                problems.append(f"update on {name}: no new values for row {idx}, edit skipped")
            else:
                new_row = _pad(values)
                # Keep cells the model left blank instead of wiping them.
                table[pos] = [new if str(new).strip() else old for new, old in zip(new_row, table[pos])]
        else:
            problems.append(f"unknown operation '{op}' on {name}, edit skipped")
            continue

    for name in TABLE_NAMES:
        tables[name], table_problems = recompute_totals(tables[name])
        problems.extend(f"{name}: {p}" for p in table_problems)
    for p in problems:
        logger.warning("apply_updates: %s", p)
    return tables, problems


def find_budget_text(event_details) -> str | None:
    """Pull the user's own budget text from the event details dict, whatever the key's case."""
    if not isinstance(event_details, dict):
        return None
    for key, value in event_details.items():
        if normalize_text(key) in ("budget", "ngan sach") and value not in (None, ""):
            return str(value)
    return None


def unpriced_tasks(tables: dict) -> list[dict]:
    """Task rows whose cost is 0, blank or unreadable."""
    out = []
    for name in TABLE_NAMES:
        table, _ = recompute_totals(tables.get(name))
        for i, row in enumerate(table[1:-1], start=1):
            if not parse_vnd_amount(row[COST_COL]):
                out.append({"table": name, "row_index": i, "task": row[0]})
    return out


def under_budget_share() -> float:
    raw = os.getenv("PLANZ_UNDER_BUDGET_SHARE")
    if not raw:
        return DEFAULT_UNDER_BUDGET_SHARE
    try:
        value = float(raw)
        if 0 <= value < 1:
            return value
    except ValueError:
        pass
    logger.error("PLANZ_UNDER_BUDGET_SHARE=%r is not a number in [0, 1); using %s", raw, DEFAULT_UNDER_BUDGET_SHARE)
    return DEFAULT_UNDER_BUDGET_SHARE


def budget_check(budget_text, tables: dict, lang: str | None = None) -> dict:
    """Compare the planned total with the user's budget, in code. note is in lang (English when unknown).

    A range budget ("15-20tr") is checked against its upper bound. The LLM never decides this.
    """
    planned = plan_total(tables)
    result = {
        "budget": budget_text,
        "budget_limit": None,
        "planned_total": format_amount(planned),
        "difference": None,
        "status": "no_budget",
        "note": say("no_budget", lang, "en"),
        "warning": None,
    }
    if not budget_text:
        return result
    rng = parse_budget_range(budget_text)
    if rng is None:
        result["status"] = "unreadable_budget"
        result["note"] = say("budget_per_unit" if parse_vnd_range(budget_text) else "budget_unreadable", lang, "en",
                             budget=budget_text)
        return result
    limit = rng[1]
    diff = limit - planned
    result.update({"budget_limit": format_amount(limit), "difference": format_amount(diff)})
    if diff >= 0:
        result["status"] = "within_budget"
        result["note"] = say("within_budget", lang, "en", left=format_amount(diff))
        used = planned / limit if limit else 1.0
        if used < under_budget_share():
            # Status stays within_budget so callers keep working; the warning says the plan looks unfinished.
            unpriced = len(unpriced_tasks(tables))
            result.update(warning="far_under_budget", used_pct=round(used * 100), unpriced_tasks=unpriced)
            result["note"] += say("far_under", lang, "en", pct=round(used * 100),
                                  unpriced=say("unpriced", lang, "en", n=unpriced) if unpriced else "")
    else:
        result["status"] = "over_budget"
        result["note"] = say("over_budget", lang, "en", over=format_amount(-diff))
    return result


def resolve_event_date(event_details, today: date | None = None) -> dict:
    """Find the event date in the details. 'date' is set only when exactly one reading fits;
    otherwise the candidates go back to the user to choose."""
    text = None
    if isinstance(event_details, dict):
        for key, value in event_details.items():
            if normalize_text(key) in _DATE_KEYS and value:
                text = str(value)
                break
    if not text:
        return {"date": None, "text": None, "candidates": [], "problems": ["No event date in the details."]}
    parsed = parse_event_dates(text, today)
    only = parsed["candidates"][0] if len(parsed["candidates"]) == 1 else None
    problems = list(parsed["problems"])
    if len(parsed["candidates"]) > 1:
        problems.append("More than one reading of the date; pick one so due dates can be set.")
    return {"date": only["solar"] if only else None, "text": text, "candidates": parsed["candidates"],
            "problems": problems}


def attach_due_dates(tables: dict, event_date_iso: str | None) -> dict:
    """Absolute due date per task from its relative deadline ('4 tuan truoc'); None when unreadable."""
    event_date = date.fromisoformat(event_date_iso) if event_date_iso else None
    result = {}
    for name in TABLE_NAMES:
        rows = []
        for row in (tables.get(name) or [])[1:-1]:
            row = _pad(row)
            offset = parse_relative_offset(row[DEADLINE_COL])
            if offset is None and name == "on_event_day":
                offset = 0  # day-of tasks often say only "morning" or a clock time
            rows.append({"task": row[0], "deadline": row[DEADLINE_COL], "offset_days": offset,
                         "due_date": due_date(event_date, offset).isoformat()
                         if event_date and offset is not None else None})
        result[name] = rows
    return result
