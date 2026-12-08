"""The state of one event, computed by code: the base for "how is the event going?" and for advice.

An open question has no filter to put in a query spec, and a model asked to judge progress from a few rows
tends to guess. event_overview() runs a fixed set of small queries and returns the numbers; attention_points()
turns them into the facts that need attention, most urgent first. A writer model can then phrase an answer
or a suggestion, but every number in it comes from here.

Same rules as query_builder: the database's clock (today_of), "overdue" = not done and deadline <= NOW()
(STATUS_SQL["overdue"]), "late" = overdue or done after the deadline (LATE), deleted tasks ignored, every
query filtered by project_id. Each part runs on its own: a query that fails is logged, named in "errors" and
left out, and the rest of the overview stands.
"""
import datetime as dt
import logging
import re

from utils.vn_parsing import normalize_text

from .query_builder import CURRENCY, LATE, MISSING_SQL, SELF_VALUES, STATUS_NAME, STATUS_SQL, today_of

logger = logging.getLogger(__name__)

SOON_DAYS = 7          # "due soon" = open, not yet overdue, deadline within this many days
OLDEST_SHOWN = 5       # overdue tasks listed, oldest first
ROWS_SHOWN = 10        # rows listed for the other task lists
MILESTONES_SHOWN = 2   # next milestones listed
MILESTONE_WATCH_DAYS = 14  # a next milestone this close with open tasks is an attention point
EXPENSE_DAYS = 30      # "recent" expenses
EXPENSES_SHOWN = 5
BUDGET_WATCH_SHARE = 0.9   # this share of the total budget spent is an attention point
RANKED_SHOWN = 3       # people named in a ranking; more only when they tie with the last one shown
RANKED_MAX = 6

_TASKS = "t.project_id = :project_id AND t.deleted = 0"
_OPEN = STATUS_SQL["open"]
_OVERDUE = STATUS_SQL["overdue"]
_SOON = f"({_OPEN} AND t.deadline > NOW() AND DATE(t.deadline) <= :soon)"
_PRIORITY = "CASE t.priority_id WHEN 1 THEN 'low' WHEN 2 THEN 'medium' WHEN 3 THEN 'high' END"


def _rows(db, sql: str, **params) -> list:
    return [dict(r) for r in db._execute(sql, parameters=params)]


def _day(value) -> str | None:
    """A date or datetime from MySQL, or the text SQLite returns, as YYYY-MM-DD."""
    if value is None or value == "":
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()[:10]
    return str(value)[:10]


def _days_between(day: str | None, today: dt.date) -> int | None:
    """Days from today to day (negative when day is past); None when day is not a date."""
    try:
        return (dt.date.fromisoformat(day) - today).days if day else None
    except ValueError:
        return None


def _num(value):
    """Counts and money as int when whole (SUM gives Decimal on MySQL, float or None on SQLite)."""
    if value is None:
        return 0
    number = float(value)
    return int(number) if number.is_integer() else number


def _task_list(db, where: str, params: dict, today: dt.date, limit: int, order: str = "t.deadline ASC, t.title ASC") -> dict:
    """{count, rows}: how many tasks match, and the first few with assignee and deadline."""
    count = _num(_rows(db, f"SELECT COUNT(*) AS n FROM planz_tasks t WHERE {_TASKS} AND {where}", **params)[0]["n"])
    rows = []
    if count:
        rows = _rows(db, f"SELECT t.title, t.deadline, {STATUS_NAME} AS status, {_PRIORITY} AS priority,"
                         " CONCAT(u.first_name, ' ', u.last_name) AS assignee, m.title AS milestone"
                         " FROM planz_tasks t LEFT JOIN planz_users u ON u.id = t.assigned_to"
                         " LEFT JOIN planz_milestones m ON m.id = t.milestone_id"
                         f" WHERE {_TASKS} AND {where} ORDER BY {order} LIMIT {int(limit)}", **params)
        for r in rows:
            r["deadline"] = _day(r["deadline"])
            days = _days_between(r["deadline"], today)
            if days is not None:
                r["days_left"] = days  # negative = days past the deadline
    return {"count": count, "rows": rows}


def _event(db, p: dict, today: dt.date) -> dict:
    rows = _rows(db, "SELECT title, start_date, deadline FROM planz_projects WHERE id = :project_id", **p)
    if not rows:
        raise LookupError(f"no project with id {p['project_id']}")
    end = _day(rows[0]["deadline"])
    return {"title": rows[0]["title"], "start_date": _day(rows[0]["start_date"]), "end_date": end,
            "days_left": _days_between(end, today)}


def _task_counts(db, p: dict) -> dict:
    row = _rows(db, "SELECT COUNT(*) AS total, SUM(t.status_id = 1) AS todo, SUM(t.status_id = 2) AS in_progress,"
                    f" SUM(t.status_id = 3) AS done, SUM({_OPEN}) AS open, SUM({_OVERDUE}) AS overdue,"
                    f" SUM({STATUS_SQL['done_late']}) AS done_late, SUM({LATE}) AS late"
                    f" FROM planz_tasks t WHERE {_TASKS}", **p)[0]
    out = {k: _num(v) for k, v in row.items()}
    out["percent_done"] = round(100 * out["done"] / out["total"], 1) if out["total"] else 0
    return out


def _people(db, p: dict) -> list:
    """Per assignee: tasks, open, overdue, due soon. Collaborators are not counted: the assignee owns the task."""
    rows = _rows(db, "SELECT CONCAT(u.first_name, ' ', u.last_name) AS person, COUNT(*) AS tasks,"
                     f" SUM({_OPEN}) AS open, SUM({_OVERDUE}) AS overdue, SUM({_SOON}) AS due_soon"
                     " FROM planz_tasks t JOIN planz_users u ON u.id = t.assigned_to"
                     f" WHERE {_TASKS} GROUP BY u.id, u.first_name, u.last_name", **p)
    rows = [{"person": r["person"], **{k: _num(r[k]) for k in ("tasks", "open", "overdue", "due_soon")}} for r in rows]
    return sorted(rows, key=lambda r: (-r["overdue"], -r["open"], r["person"] or ""))


def _milestones(db, p: dict, today: dt.date) -> dict:
    rows = _rows(db, "SELECT m.title, m.due_date, COUNT(t.id) AS tasks, COALESCE(SUM(t.status_id = 3), 0) AS done,"
                     f" COALESCE(SUM({_OPEN}), 0) AS open, COALESCE(SUM({_OVERDUE}), 0) AS overdue"
                     " FROM planz_milestones m LEFT JOIN planz_tasks t ON t.milestone_id = m.id AND t.deleted = 0"
                     " AND t.project_id = :project_id WHERE m.project_id = :project_id AND m.deleted = 0"
                     " GROUP BY m.id, m.title, m.due_date ORDER BY m.due_date ASC, m.title ASC", **p)
    coming, past_open = [], []
    for r in rows:
        due = _day(r["due_date"])
        days = _days_between(due, today)
        tasks, done = _num(r["tasks"]), _num(r["done"])
        row = {"title": r["title"], "due_date": due, "days_left": days, "tasks": tasks, "done": done,
               "open": _num(r["open"]), "overdue": _num(r["overdue"]),
               "percent_done": round(100 * done / tasks, 1) if tasks else 0}
        if days is not None and days >= 0:
            coming.append(row)
        elif days is not None and row["open"]:
            past_open.append(row)
    return {"total": len(rows), "next": coming[:MILESTONES_SHOWN], "past_open": past_open}


def _budget(db, p: dict) -> dict:
    spent = ("COALESCE((SELECT SUM(e.amount) FROM planz_expenses e WHERE e.budget_id = b.id"
             " AND e.project_id = :project_id), 0)")
    total = _rows(db, "SELECT (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id)"
                      " AS total_budget, (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses"
                      f" WHERE project_id = :project_id) AS total_spent, {CURRENCY} AS currency", **p)[0]
    budget, used = _num(total["total_budget"]), _num(total["total_spent"])
    categories = _rows(db, f"SELECT b.title AS category, b.budget, {spent} AS spent FROM planz_budgets b"
                           " WHERE b.project_id = :project_id ORDER BY b.title ASC", **p)
    over = [{"category": c["category"], "budget": _num(c["budget"]), "spent": _num(c["spent"]),
             "over_by": _num(float(c["spent"] or 0) - float(c["budget"] or 0))}
            for c in categories if float(c["spent"] or 0) > float(c["budget"] or 0)]
    return {"total_budget": budget, "total_spent": used, "remaining": _num(float(budget) - float(used)),
            "percent_spent": round(100 * used / budget, 1) if budget else None, "currency": total["currency"],
            "categories": len(categories), "over": sorted(over, key=lambda c: (-c["over_by"], c["category"]))}


def _expenses(db, p: dict, today: dt.date) -> dict:
    since = (today - dt.timedelta(days=EXPENSE_DAYS)).isoformat()
    window = ("e.project_id = :project_id AND DATE(e.expense_date) >= :since AND DATE(e.expense_date) <= :today")
    params = {**p, "since": since, "today": today.isoformat()}
    total = _rows(db, f"SELECT COUNT(*) AS n, COALESCE(SUM(e.amount), 0) AS amount FROM planz_expenses e"
                      f" WHERE {window}", **params)[0]
    rows = _rows(db, "SELECT e.title, e.amount, e.expense_date, COALESCE(b.title, 'No category') AS category"
                     " FROM planz_expenses e LEFT JOIN planz_budgets b ON b.id = e.budget_id"
                     f" WHERE {window} ORDER BY e.amount DESC, e.expense_date DESC, e.title ASC"
                     f" LIMIT {EXPENSES_SHOWN}", **params)
    return {"days": EXPENSE_DAYS, "since": since, "count": _num(total["n"]), "total": _num(total["amount"]),
            "largest": [{"title": r["title"], "amount": _num(r["amount"]), "date": _day(r["expense_date"]),
                         "category": r["category"]} for r in rows]}


def event_overview(db, project_id: int) -> dict:
    """The event's numbers as of the database's clock.

    Keys (a part whose query failed is missing and named in "errors"):
      today, project_id
      event        {title, start_date, end_date, days_left}
      tasks        {total, todo, in_progress, done, open, overdue, done_late, late, percent_done}
      overdue      {count, rows}  open tasks past their deadline, the oldest first
      due_soon     {days, until, count, rows}  open tasks due in the next SOON_DAYS days, soonest first
      no_assignee  {count, rows}  open tasks nobody is assigned to
      no_deadline  {count, rows}  open tasks without a deadline
      people       [{person, tasks, open, overdue, due_soon}]  per assignee, most overdue first
      milestones   {total, next, past_open}  rows {title, due_date, days_left, tasks, done, open, overdue, percent_done}
      budget       {total_budget, total_spent, remaining, percent_spent, currency, categories, over}
      expenses     {days, since, count, total, largest}  the last EXPENSE_DAYS days
      errors       {part: "ErrorType: message"}
    Task rows are {title, deadline, days_left, status, priority, assignee, milestone}; days_left is negative
    for a deadline already past.
    """
    today = today_of(db)
    p = {"project_id": project_id}
    soon = {**p, "soon": (today + dt.timedelta(days=SOON_DAYS)).isoformat()}
    out = {"today": today.isoformat(), "project_id": project_id, "errors": {}}
    parts = {
        "event": lambda: _event(db, p, today),
        "tasks": lambda: _task_counts(db, p),
        "overdue": lambda: _task_list(db, _OVERDUE, p, today, OLDEST_SHOWN),
        "due_soon": lambda: {"days": SOON_DAYS, "until": soon["soon"], **_task_list(db, _SOON, soon, today, ROWS_SHOWN)},
        "no_assignee": lambda: _task_list(db, f"{_OPEN} AND {MISSING_SQL['assignee']}", p, today, ROWS_SHOWN,
                                          "t.deadline IS NULL, t.deadline ASC, t.title ASC"),
        "no_deadline": lambda: _task_list(db, f"{_OPEN} AND {MISSING_SQL['deadline']}", p, today, ROWS_SHOWN,
                                          "t.title ASC"),
        "people": lambda: _people(db, soon),
        "milestones": lambda: _milestones(db, p, today),
        "budget": lambda: _budget(db, p),
        "expenses": lambda: _expenses(db, p, today),
    }
    for name, compute in parts.items():
        try:
            out[name] = compute()
        except Exception as e:  # one failed query must not lose the rest of the overview
            logger.warning("Event overview: part %r failed for project %s and is left out: %s: %s",
                           name, project_id, type(e).__name__, e)
            out["errors"][name] = f"{type(e).__name__}: {str(e)[:200]}"
    return out


def scoped_overview(rows: list, today: dt.date, scope: dict, extra: dict | None = None) -> dict:
    """The same figures for a PART of the event: the open tasks of one person, a milestone, a category or a
    period, as the query builder listed them (rows with title, deadline, assignee, ...).

    Keys as in event_overview where they apply (today, tasks, overdue, due_soon, no_assignee, no_deadline,
    people), plus scope (what the part is, as the builder matched it) and open_tasks (every row, soonest
    first). attention_points() reads it unchanged. extra (part_figures) adds what open tasks cannot show:
    progress (done of all the part's tasks), part_budget (a category part) and part_milestone (a milestone
    part)."""
    until = today + dt.timedelta(days=SOON_DAYS)
    tasks = []
    for r in rows or []:
        day = _day(r.get("deadline"))
        row = {k: r.get(k) for k in ("title", "status", "priority", "assignee", "collaborators", "milestone", "category")
               if r.get(k) not in (None, "")}
        row["deadline"] = day
        days = _days_between(day, today)
        if days is not None:
            row["days_left"] = days
        tasks.append(row)
    tasks.sort(key=lambda r: (r["deadline"] is None, r["deadline"] or "", str(r.get("title") or "")))
    late = [r for r in tasks if r.get("days_left") is not None and r["days_left"] < 0]
    soon = [r for r in tasks if r.get("days_left") is not None and 0 <= r["days_left"] <= SOON_DAYS]
    people = {}
    for r in tasks:
        who = people.setdefault(r.get("assignee") or "Unassigned", {"open": 0, "overdue": 0, "due_soon": 0})
        who["open"] += 1
        who["overdue"] += r in late
        who["due_soon"] += r in soon

    def part(found, shown=ROWS_SHOWN):
        return {"count": len(found), "rows": found[:shown]}

    return {"today": today.isoformat(), "scope": scope, "tasks": {"open": len(tasks), "overdue": len(late)},
            **(extra or {}),
            "overdue": part(late), "due_soon": {"days": SOON_DAYS, "until": until.isoformat(), **part(soon)},
            "no_assignee": part([r for r in tasks if not r.get("assignee")]),
            "no_deadline": part([r for r in tasks if r["deadline"] is None]),
            "people": sorted(({"person": k, "tasks": v["open"], **v} for k, v in people.items() if k != "Unassigned"),
                             key=lambda r: (-r["overdue"], -r["open"], r["person"])),
            "open_tasks": tasks[:30]}


def part_figures(db, project_id: int, today: dt.date, scope: dict, status_counts: list | None) -> dict:
    """What a part's open tasks cannot show, for scoped_overview(extra=...): progress from the builder's count
    of the part's tasks by status (rows with tasks and done), the budget of a category part and the due date
    of a milestone part. Anything that fails is logged and left out; the overview still stands without it."""
    out = {}
    try:
        total = sum(int(_num(r.get("tasks")) or 0) for r in status_counts or [])
        done = sum(int(_num(r.get("done")) or 0) for r in status_counts or [])
        if total:
            out["progress"] = {"total": total, "done": done, "open": total - done,
                               "percent_done": round(100 * done / total, 1)}
    except (TypeError, ValueError, AttributeError) as e:
        logger.warning("Part progress left out, unreadable status counts %r: %s", status_counts, e)
    p = {"project_id": project_id}
    category, milestone = scope.get("category"), scope.get("milestone")
    if isinstance(category, str) and category.strip():
        try:
            rows = _rows(db, "SELECT b.title, b.budget, COALESCE((SELECT SUM(e.amount) FROM planz_expenses e"
                             " WHERE e.budget_id = b.id AND e.project_id = :project_id), 0) AS spent,"
                             f" {CURRENCY} AS currency FROM planz_budgets b"
                             " WHERE b.project_id = :project_id AND b.title = :title", **p, title=category)
            if rows:
                budget, spent = _num(rows[0]["budget"]) or 0, _num(rows[0]["spent"]) or 0
                out["part_budget"] = {"category": rows[0]["title"], "budget": budget, "spent": spent,
                                      "remaining": _num(float(budget) - float(spent)),
                                      "percent_spent": round(100 * spent / budget, 1) if budget else None,
                                      "currency": rows[0]["currency"]}
        except Exception as e:
            logger.warning("Budget of category %r left out of the part overview: %s: %s", category,
                           type(e).__name__, e)
    if isinstance(milestone, str) and milestone.strip():
        try:
            rows = _rows(db, "SELECT title, due_date FROM planz_milestones WHERE project_id = :project_id"
                             " AND deleted = 0 AND title = :title", **p, title=milestone)
            if rows:
                due = _day(rows[0]["due_date"])
                out["part_milestone"] = {"title": rows[0]["title"], "due_date": due,
                                         "days_left": _days_between(due, today)}
        except Exception as e:
            logger.warning("Milestone %r left out of the part overview: %s: %s", milestone, type(e).__name__, e)
    return out


# ---------- facts that need attention ----------

def _count(n: int, noun: str, plural: str = "") -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {plural or noun + 's'}"


def _money(amount, currency) -> str:
    text = f"{amount:,.0f}" if float(amount).is_integer() else f"{amount:,.2f}"
    return f"{text} {currency}" if currency else text


def _ago(days_left: int | None) -> str:
    if days_left is None:
        return ""
    if days_left == 0:
        return " (today)"
    return f" ({_count(-days_left, 'day')} ago)" if days_left < 0 else f" (in {_count(days_left, 'day')})"


def attention_points(overview: dict, focus: str | None = None) -> list:
    """The facts in an overview that need attention, most urgent first: what is already late or overspent,
    then what is coming, then gaps in the data. focus ("chase" / "workload", see advice_focus) puts a
    ranking of people first, the one the question asks for.

    Each point is {kind, fact, numbers, rows}: fact is one plain-English sentence with its numbers, numbers
    the same values by name, rows the rows behind it. Only what the overview shows: no opinion, no cause,
    nothing about parts that are missing. An empty list means the data shows nothing that needs attention.
    Kinds, in order: overdue_tasks, person_overdue, milestone_past_open, budget_overspent, over_budget,
    milestone_next, due_soon, no_assignee, no_deadline, budget_nearly_spent.
    """
    points = []

    def add(kind, fact, numbers, rows):
        points.append({"kind": kind, "fact": fact, "numbers": numbers, "rows": rows})

    overdue = overview.get("overdue") or {}
    if overdue.get("count"):
        fact = f"{_count(overdue['count'], 'open task')} {'is' if overdue['count'] == 1 else 'are'} past the deadline"
        if overdue.get("rows"):
            first = overdue["rows"][0]
            fact += (f"; the oldest is '{first['title']}', due {first['deadline']}{_ago(first.get('days_left'))},"
                     f" assigned to {first.get('assignee') or 'nobody'}")
        add("overdue_tasks", fact + ".", {"overdue": overdue["count"]}, overdue.get("rows") or [])

    behind = [r for r in overview.get("people") or [] if r["overdue"]]
    if behind:
        top = behind[:3]
        fact = "; ".join(f"{r['person']} has {_count(r['overdue'], 'overdue task')} of {r['open']} open" for r in top)
        if len(behind) > len(top):
            fact += f"; {_count(len(behind) - len(top), 'more person', 'more people')} with overdue tasks"
        add("person_overdue", fact + ".", {"people_with_overdue": len(behind)}, behind)

    milestones = overview.get("milestones") or {}
    for m in milestones.get("past_open") or []:
        add("milestone_past_open",
            f"Milestone '{m['title']}' was due {m['due_date']}{_ago(m['days_left'])} and still has"
            f" {m['open']} of {_count(m['tasks'], 'task')} open.",
            {"open": m["open"], "tasks": m["tasks"], "days_left": m["days_left"]}, [m])

    budget = overview.get("budget") or {}
    currency = budget.get("currency")
    if budget and budget["remaining"] < 0:
        add("budget_overspent",
            f"The event has spent {_money(budget['total_spent'], currency)} against a total budget of"
            f" {_money(budget['total_budget'], currency)}: {_money(-budget['remaining'], currency)} over.",
            {"total_spent": budget["total_spent"], "total_budget": budget["total_budget"],
             "over_by": -budget["remaining"]}, [])
    if budget.get("over"):
        over = budget["over"]
        names = "; ".join(f"'{c['category']}' by {_money(c['over_by'], currency)} (spent {_money(c['spent'], currency)}"
                          f" of {_money(c['budget'], currency)})" for c in over[:3])
        more = f"; and {len(over) - 3} more" if len(over) > 3 else ""
        add("over_budget", f"{_count(len(over), 'budget category', 'budget categories')}"
                           f" {'is' if len(over) == 1 else 'are'} over plan: {names}{more}.",
            {"categories_over": len(over), "over_by": sum(c["over_by"] for c in over)}, over)

    for m in (milestones.get("next") or [])[:1]:
        if m["open"] and m["days_left"] is not None and m["days_left"] <= MILESTONE_WATCH_DAYS:
            add("milestone_next",
                f"The next milestone, '{m['title']}', is due {m['due_date']}{_ago(m['days_left'])}: {m['done']} of"
                f" {_count(m['tasks'], 'task')} done, {m['open']} open, {m['overdue']} of them overdue.",
                {"days_left": m["days_left"], "tasks": m["tasks"], "done": m["done"], "open": m["open"],
                 "overdue": m["overdue"]}, [m])

    soon = overview.get("due_soon") or {}
    if soon.get("count"):
        fact = (f"{_count(soon['count'], 'open task')} {'is' if soon['count'] == 1 else 'are'} due in the next"
                f" {soon['days']} days (by {soon['until']})")
        if soon.get("rows"):
            first = soon["rows"][0]
            fact += f"; the first is '{first['title']}' on {first['deadline']}, assigned to {first.get('assignee') or 'nobody'}"
        add("due_soon", fact + ".", {"due_soon": soon["count"], "days": soon["days"]}, soon.get("rows") or [])

    for key, kind, what in (("no_assignee", "no_assignee", "nobody assigned"), ("no_deadline", "no_deadline", "no deadline")):
        part = overview.get(key) or {}
        if part.get("count"):
            verb = "has" if part["count"] == 1 else "have"
            add(kind, f"{_count(part['count'], 'open task')} {verb} {what}.", {key: part["count"]}, part.get("rows") or [])

    if budget and budget["remaining"] >= 0 and budget.get("percent_spent") is not None \
            and budget["percent_spent"] >= 100 * BUDGET_WATCH_SHARE:
        add("budget_nearly_spent",
            f"{budget['percent_spent']}% of the total budget is spent: {_money(budget['total_spent'], currency)} of"
            f" {_money(budget['total_budget'], currency)}, {_money(budget['remaining'], currency)} left.",
            {"percent_spent": budget["percent_spent"], "remaining": budget["remaining"]}, [])
    ranked = ranking_point(overview, focus) if focus else None
    if ranked is not None:
        points.insert(0, ranked)
    return points


def _top(rows: list, key) -> list:
    """The first RANKED_SHOWN rows with a figure above 0, and any that tie with the last of them."""
    rows = [r for r in rows if key(r) > 0]
    if len(rows) <= RANKED_SHOWN:
        return rows
    cut = key(rows[RANKED_SHOWN - 1])
    return [r for i, r in enumerate(rows) if i < RANKED_SHOWN or key(r) == cut][:RANKED_MAX]


def ranking_point(overview: dict, focus: str | None) -> dict | None:
    """People ranked for advice, by code: "chase" by open tasks overdue or due soon, "workload" by open tasks.
    A model asked "who should I push first" from a table of people picked by feel; here the order is fixed."""
    people = [r for r in overview.get("people") or [] if r.get("person") and r["person"] != "Unassigned"]
    days = (overview.get("due_soon") or {}).get("days", SOON_DAYS)
    if focus == "chase":
        def key(r):
            return int(r.get("overdue") or 0) + int(r.get("due_soon") or 0)
        ranked = _top(sorted(people, key=lambda r: (-key(r), -int(r.get("overdue") or 0), r["person"])), key)
        if not ranked:
            fact = f"Nobody has an open task overdue or due in the next {days} days."
        else:
            fact = (f"People with the most open tasks overdue or due in the next {days} days: " + "; ".join(
                f"{r['person']} {key(r)} ({r['overdue']} overdue, {r['due_soon']} due soon, {r['open']} open in all)"
                for r in ranked) + ".")
        return {"kind": "chase", "fact": fact, "numbers": {"people": len(ranked), "days": days}, "rows": ranked}
    if focus == "workload":
        def key(r):
            return int(r.get("open") or 0)
        busy = [r for r in people if key(r)]
        ranked = _top(sorted(people, key=lambda r: (-key(r), -int(r.get("overdue") or 0), r["person"])), key)
        if not ranked:
            fact = "Nobody has an open task."
        else:
            fact = ("Most open tasks per person: " + "; ".join(
                f"{r['person']} {key(r)} ({r['overdue']} overdue)" for r in ranked)
                + f". {_count(len(busy), 'person has', 'people have')} open tasks,"
                  f" {sum(key(r) for r in busy)} open tasks in all.")
        return {"kind": "workload", "fact": fact, "numbers": {"people": len(ranked), "days": days}, "rows": ranked}
    return None


# ---------- what the question asks of an overview, and the lines code writes ----------

# "Will it be ready / on track": the figures show where things stand, never whether the event will make it.
_VERDICT = re.compile(r"\b(?:kip|dung tien do|cham tien do|tre tien do|on (?:khong|ko|k|hong|chua)|on track|off track"
                      r"|in time|on time|on schedule|behind schedule|make it|be ready|ready in time|going ok)\b")
# "Who should I chase first" and "is anyone carrying too much": a ranking of people, see ranking_point.
_CHASE = re.compile(r"\b(?:giuc|hoi thuc|thuc giuc|doc thuc|don doc|nhac nho|nhac ai|theo sat|chase|nudge"
                    r"|remind(?! me)|follow up)\b")
_WORKLOAD = re.compile(r"\b(?:om nhieu|om qua|nhieu viec nhat|nhieu task nhat|nhieu viec qua(?! han)|qua nhieu viec"
                       r"|qua tai|overloaded|workload|busiest|too much on|too many tasks|most tasks)\b")


def asks_verdict(message: str) -> bool:
    return bool(_VERDICT.search(normalize_text(message)))


def advice_focus(message: str) -> str | None:
    """"chase" when the message asks whom to push, "workload" when it asks who has too much; None otherwise."""
    text = normalize_text(message)
    if _CHASE.search(text):
        return "chase"
    if _WORKLOAD.search(text):
        return "workload"
    return None


def verdict_note(lang) -> str:
    """The fixed last line of an answer to "will it be ready": the data has no forecast in it."""
    if lang == "vi":
        return "S\u1ed1 li\u1ec7u ch\u1ec9 cho th\u1ea5y t\u00ecnh tr\u1ea1ng \u0111\u1ebfn h\u00f4m nay, kh\u00f4ng d\u1ef1 b\u00e1o \u0111\u01b0\u1ee3c s\u1ef1 ki\u1ec7n c\u00f3 k\u1ecbp hay kh\u00f4ng."
    return "These figures show where things stand today; they cannot say whether the event will be ready in time."


def ranking_line(point: dict | None, lang) -> str:
    """The ranking of a "chase" or "workload" point as one plain sentence, written by code under the status
    line: the model was told to lead with it and still ordered by its own reading. Empty for other points."""
    if not point or point.get("kind") not in ("chase", "workload") or not point.get("rows"):
        return ""
    vi = lang == "vi"
    rows = point["rows"]
    if point["kind"] == "chase":
        days = (point.get("numbers") or {}).get("days", SOON_DAYS)
        head = (f"N\u00ean gi\u1ee5c tr\u01b0\u1edbc (vi\u1ec7c tr\u1ec5 h\u1ea1n ho\u1eb7c \u0111\u1ebfn h\u1ea1n trong {days} ng\u00e0y t\u1edbi)" if vi
                else f"To chase first (open tasks overdue or due in the next {days} days)")
        items = [f"{r['person']} {r['overdue'] + r['due_soon']} ({r['overdue']} tr\u1ec5 h\u1ea1n, {r['due_soon']} s\u1eafp \u0111\u1ebfn h\u1ea1n)"
                 if vi else f"{r['person']} {r['overdue'] + r['due_soon']} ({r['overdue']} overdue, {r['due_soon']} due soon)"
                 for r in rows]
    else:
        head = "Nhi\u1ec1u vi\u1ec7c ch\u01b0a xong nh\u1ea5t" if vi else "Most open tasks"
        items = [f"{r['person']} {r['open']} ({r['overdue']} tr\u1ec5 h\u1ea1n)" if vi
                 else f"{r['person']} {r['open']} ({r['overdue']} overdue)" for r in rows]
    return f"{head}: {'; '.join(items)}."


def _date_text(day) -> str:
    day = str(day or "")[:10]
    return f"{day[8:10]}/{day[5:7]}/{day[:4]}" if len(day) == 10 else day


def _pct(value) -> str:
    return f"{float(value):g}%"


def scope_label(scope: dict, lang) -> str:
    """A part of the event in a few words ("category Venue", "your tasks"), from builder matches or spec values."""
    vi = lang == "vi"
    parts = []
    person = str(scope.get("person") or "").strip()
    if person == "the user asking" or person.lower() in SELF_VALUES:
        parts.append("vi\u1ec7c c\u1ee7a b\u1ea1n" if vi else "your tasks")
    elif person:
        parts.append(f"vi\u1ec7c c\u1ee7a {person}" if vi else f"{person}'s tasks")
    for key, vi_word, en_word in (("role", "vai tr\u00f2", "role"), ("milestone", "m\u1ed1c", "milestone"),
                                  ("category", "h\u1ea1ng m\u1ee5c", "category")):
        value = str(scope.get(key) or "").strip()
        if value:
            parts.append(f"{vi_word if vi else en_word} {value}")
    start, end = _date_text(scope.get("date_from")), _date_text(scope.get("date_to"))
    if start or end:
        if vi:
            parts.append(f"h\u1ea1n t\u1eeb {start} \u0111\u1ebfn {end}" if start and end else (f"h\u1ea1n t\u1eeb {start}" if start else f"h\u1ea1n \u0111\u1ebfn {end}"))
        else:
            parts.append(f"due {start} to {end}" if start and end else (f"due from {start}" if start else f"due by {end}"))
    return ", ".join(parts)


def _milestone_text(title, due, days, vi: bool) -> str:
    when = _date_text(due)
    if days is None:
        return f"M\u1ed1c {title}: h\u1ea1n {when}" if vi else f"Milestone {title}: due {when}"
    if days == 0:
        return f"M\u1ed1c {title}: h\u1ea1n h\u00f4m nay ({when})" if vi else f"Milestone {title}: due today ({when})"
    if days > 0:
        return (f"M\u1ed1c {title}: h\u1ea1n {when}, c\u00f2n {days} ng\u00e0y" if vi
                else f"Milestone {title}: due {when}, in {_count(days, 'day')}")
    return (f"M\u1ed1c {title}: h\u1ea1n {when}, \u0111\u00e3 qua {-days} ng\u00e0y" if vi
            else f"Milestone {title}: was due {when}, {_count(-days, 'day')} ago")


def status_line(figures: dict, lang) -> str:
    """The figures every overview starts from, as plain sentences written by code so they are always there
    and always right. The event: days to its deadline, tasks done of all, open and overdue, budget spent.
    A part: its tasks done of all (or open, when the count by status is missing), its budget when it is a
    category, its due date when it is a milestone. Empty when no figure is there."""
    vi = lang == "vi"
    out = []
    scope = figures.get("scope")
    tasks = figures.get("tasks") or {}
    if scope is None:
        event = figures.get("event") or {}
        days, end = event.get("days_left"), _date_text(event.get("end_date"))
        title = event.get("title") or ("S\u1ef1 ki\u1ec7n" if vi else "The event")
        if days is not None and days >= 0:
            out.append(f"{title}: c\u00f2n {days} ng\u00e0y \u0111\u1ebfn h\u1ea1n ch\u00f3t ({end})" if vi
                       else f"{title}: {_count(days, 'day')} to its deadline ({end})")
        elif days is not None:
            out.append(f"{title}: h\u1ea1n ch\u00f3t \u0111\u00e3 qua {-days} ng\u00e0y ({end})" if vi
                       else f"{title}: its deadline was {_count(-days, 'day')} ago ({end})")
        if tasks.get("total"):
            out.append(f"{tasks['done']}/{tasks['total']} vi\u1ec7c \u0111\u00e3 xong ({_pct(tasks['percent_done'])}),"
                       f" {tasks['open']} vi\u1ec7c ch\u01b0a xong, {tasks['overdue']} vi\u1ec7c tr\u1ec5 h\u1ea1n" if vi
                       else f"{tasks['done']} of {_count(tasks['total'], 'task')} done ({_pct(tasks['percent_done'])}),"
                            f" {tasks['open']} open, {tasks['overdue']} overdue")
        budget = figures.get("budget") or {}
        if budget.get("total_budget"):
            spent, plan, cur = budget["total_spent"], budget["total_budget"], budget.get("currency")
            share = f" ({_pct(budget['percent_spent'])})" if budget.get("percent_spent") is not None else ""
            out.append(f"\u0110\u00e3 chi {_money(spent, cur)} tr\u00ean t\u1ed5ng ng\u00e2n s\u00e1ch {_money(plan, cur)}{share}" if vi
                       else f"{_money(spent, cur)} spent of a total budget of {_money(plan, cur)}{share}")
        return " ".join(s + "." for s in out)
    label = scope_label(scope, lang) or ("Ph\u1ea7n n\u00e0y" if vi else "This part")
    label = label[:1].upper() + label[1:]
    progress = figures.get("progress")
    overdue = int(tasks.get("overdue") or 0)
    if progress and progress.get("total"):
        out.append(f"{label}: {progress['done']}/{progress['total']} vi\u1ec7c \u0111\u00e3 xong ({_pct(progress['percent_done'])}),"
                   f" {progress['open']} vi\u1ec7c ch\u01b0a xong, {overdue} vi\u1ec7c tr\u1ec5 h\u1ea1n" if vi
                   else f"{label}: {progress['done']} of {_count(progress['total'], 'task')} done"
                        f" ({_pct(progress['percent_done'])}), {progress['open']} open, {overdue} overdue")
    else:
        out.append(f"{label}: {tasks.get('open', 0)} vi\u1ec7c ch\u01b0a xong, {overdue} vi\u1ec7c tr\u1ec5 h\u1ea1n" if vi
                   else f"{label}: {tasks.get('open', 0)} open, {overdue} overdue")
    budget = figures.get("part_budget")
    if budget and budget.get("budget"):
        cur, cat = budget.get("currency"), budget["category"]
        spent, plan, left = budget["spent"], budget["budget"], budget["remaining"]
        if left >= 0:
            share = f" ({_pct(budget['percent_spent'])})" if budget.get("percent_spent") is not None else ""
            out.append(f"Ng\u00e2n s\u00e1ch {cat}: \u0111\u00e3 chi {_money(spent, cur)} tr\u00ean {_money(plan, cur)}{share},"
                       f" c\u00f2n {_money(left, cur)}" if vi
                       else f"Budget of {cat}: {_money(spent, cur)} spent of {_money(plan, cur)}{share},"
                            f" {_money(left, cur)} left")
        else:
            out.append(f"Ng\u00e2n s\u00e1ch {cat}: \u0111\u00e3 chi {_money(spent, cur)} tr\u00ean {_money(plan, cur)}, v\u01b0\u1ee3t {_money(-left, cur)}"
                       if vi else f"Budget of {cat}: {_money(spent, cur)} spent of {_money(plan, cur)},"
                                  f" {_money(-left, cur)} over")
    milestone = figures.get("part_milestone")
    if milestone and milestone.get("due_date"):
        out.append(_milestone_text(milestone["title"], milestone["due_date"], milestone.get("days_left"), vi))
    return " ".join(s + "." for s in out)
