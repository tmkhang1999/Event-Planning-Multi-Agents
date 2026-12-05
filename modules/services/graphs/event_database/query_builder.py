"""Query builder for chat questions: the model fills one QuerySpec, code writes and runs the SQL.

Replaces the nine fixed queries in chat_tools.py (PLANZ_CHAT_BUILDER=off brings them back). One spec covers
tasks, expenses, budgets, people, milestones and the event, with the filters people actually ask for:
person (assignee or collaborator), role, status, milestone, category, priority, a date range, missing
fields, words from a title, order and limit, and list / count / total with an optional group. On realistic
chat logs most wrong answers came from filters the old tools could not express (milestone, date range,
category, priority) and from text-to-SQL guessing codes and joins; here codes and joins are code.

The prompt lists this project's people, roles, milestones, categories and task titles, so the model copies
exact values; code then matches them again without accents and refuses values the project does not have.
A question the spec cannot express sets 'unsupported' and goes to text-to-SQL as before.
"""
import datetime as dt
import logging
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from utils.vn_parsing import normalize_text

logger = logging.getLogger(__name__)

MAX_ROWS = 50
MAX_TITLES_IN_PROMPT = 200
STATUS_NAME = "CASE t.status_id WHEN 1 THEN 'to do' WHEN 2 THEN 'in progress' WHEN 3 THEN 'done' ELSE 'other' END"
PRIORITY_ID = {"low": 1, "medium": 2, "high": 3}
LATE = ("(t.deadline <= NOW() AND (t.status_id IN (1, 2) OR "
        "(t.status_id = 3 AND t.status_changed_at > t.deadline)))")
STATUS_SQL = {"todo": "t.status_id = 1", "in_progress": "t.status_id = 2", "done": "t.status_id = 3",
              "open": "t.status_id IN (1, 2)", "late": LATE,
              "overdue": "(t.status_id IN (1, 2) AND t.deadline <= NOW())",
              "done_late": "(t.status_id = 3 AND t.status_changed_at > t.deadline)"}
MISSING_SQL = {"assignee": "t.assigned_to = 0", "deadline": "t.deadline IS NULL",
               "category": "t.budget_id = 0", "milestone": "t.milestone_id = 0"}
CURRENCY = ("COALESCE((SELECT currency_symbol FROM planz_currency WHERE project_id = :project_id LIMIT 1), "
            "(SELECT setting_value FROM planz_settings WHERE setting_name = 'currency_symbol'))")
SELF_VALUES = ("me", "my", "i", "myself", "t\u00f4i", "toi", "tui", "m\u00ecnh", "em")
STOP_WORDS = {"viec", "cong", "task", "the", "a", "an", "of", "for", "cai", "vu", "ben", "phan", "khoan", "chi",
              "tien", "cho", "va", "and", "to", "hom", "le", "nhung", "cac"}

PROMPT = """Turn the user's question about their event into a query spec. Code runs it; you only fill fields.

Today is {today} ({weekday}). This week: {week_start} to {week_end}. Next week: {next_start} to {next_end}.
This month: {month_start} to {month_end}. Last month: {last_month_start} to {last_month_end}.

This event's data (copy values exactly as listed; never invent one):
People: {people}
Roles: {roles}
Milestones: {milestones}
Budget categories: {categories}
Task titles: {tasks}

subject: what the answer lists or counts.
- tasks: tasks, deadlines, who does what, progress. "my tasks" -> person 'me'.
- expenses: individual payments (deposits, costs paid). total = sum of amounts.
- budgets: planned budget per category with spent and remaining; over_budget / unused filters; total = whole
  event budget, spent and remaining.
- people: who is on the event, with roles; role filter; text = a task title for the people on that task.
- milestones: milestones with task counts; order soonest/latest + limit 1 for the first/last; date_from today
  for the next one.
- event: the event's name, description, dates.
- none: not about this event's data, or it needs something no field below can express.

Fields (leave the rest null):
- measure: list (default), count, or total (sum of expense amounts; budgets: overall totals).
- group_by: person, status, milestone, category (tasks); category or month (expenses). With count or total.
- person: 'me' for the user asking (em, minh, toi, I, me), or a name from People as the user wrote it.
- person_part: assignee (phu trach, responsible), collaborator (helping, lam cung, phu), or any (default).
- status: todo, in_progress, done, open (not done), overdue (not done and past deadline), late (overdue or
  done after the deadline), done_late.
- milestone: one value from the list above.
- category: one value from the list, or several joined with ' | ' ("venue and decor together"). Also filters
  tasks and expenses.
- priority: low, medium, high.
- text: the few words of a task or expense title the user means ("vu thiep" -> a title with 'thiep').
- date_from, date_to: YYYY-MM-DD, inclusive, from the dates above. For tasks they filter date_field.
- date_field (tasks): deadline (default), completed, created.
- missing (tasks): assignee, deadline, category, milestone.
- min_amount (expenses): amounts above this, in plain units ("20tr" = 20000000).
- order: soonest/latest (by date), largest/smallest (by amount or count), newest/oldest. limit: top N.
- unsupported: anything the question needs that these fields cannot do (a comparison of two periods, a
  percentage, an arithmetic what-if). Then still fill what you can.

Examples (spec fields not shown are null):
- "what is the biggest payment so far" -> subject expenses, order largest, limit 1
- "list the payments made in March" -> subject expenses, date_from/date_to = that month (a list, not a total)
- "how much did we spend in March" -> subject expenses, measure total, date range of March
- "spent per month" -> subject expenses, measure total, group_by month
- "photo and music spending combined" -> subject expenses, measure total, category "<photo> | <music>"
- "which category has spent the most" -> subject budgets, order largest, limit 1
- "how much budget is left overall" -> subject budgets, measure total
- "which tasks of the Reception milestone are overdue" -> subject tasks, milestone Reception, status overdue
- "how many tasks are done out of all" -> subject tasks, measure count (no status: the count shows done/open)
- "who is the photographer" -> subject people, role Photographer
- "who helps with the seating plan" -> subject people, text "seating plan"
- "how many tasks does each person have" -> subject tasks, measure count, group_by person
- "who has the most overdue tasks" -> subject tasks, measure count, group_by person, status overdue,
  order largest, limit 1
- "when is the cake tasting due" -> subject tasks, text "cake tasting"
- "con duoc 100tr k" / "con 2 cu ko" (is that much money still left?) -> subject budgets, measure total
- "muc thiep con bao nhieu" -> subject budgets, category <Thiep...>
- "tong tien cuoi tru het khoan da chi" -> subject budgets, measure total
- "dat in bao nhieu thiep" (a quantity written in a task, even right after a money question) -> subject tasks,
  text "in thiep"; budgets only answer money

Vietnamese: viec = task, khoan chi = expense, hang muc = category, ngan sach = budget, cot moc = milestone,
qua han / tre han (still open) = overdue, tre (incl. done after the deadline) = late, xong = done,
chua xong / con (about tasks) = open, con / con lai / du / am (about money) = remaining budget (subject budgets),
coc = deposit, tr / cu = million, k = thousand.
"""


class QuerySpec(BaseModel):
    # Nullable everywhere: a JSON schema makes the model write every key, and small models fill a field with
    # noise unless null is allowed; nulls become the defaults below.
    subject: Literal["tasks", "expenses", "budgets", "people", "milestones", "event", "none"]
    measure: Literal["list", "count", "total"] | None = "list"
    group_by: Literal["", "person", "status", "milestone", "category", "month"] | None = ""
    person: str | None = ""
    person_part: Literal["any", "assignee", "collaborator"] | None = "any"
    status: Literal["any", "todo", "in_progress", "done", "open", "overdue", "late", "done_late"] | None = "any"
    milestone: str | None = ""
    category: str | None = ""
    priority: Literal["any", "low", "medium", "high"] | None = "any"
    role: str | None = ""
    text: str | None = ""
    date_from: str | None = ""
    date_to: str | None = ""
    date_field: Literal["deadline", "completed", "created"] | None = "deadline"
    missing: Literal["", "assignee", "deadline", "category", "milestone"] | None = ""
    over_budget: bool | None = False
    unused: bool | None = False
    min_amount: float | None = 0
    order: Literal["", "soonest", "latest", "largest", "smallest", "newest", "oldest"] | None = ""
    limit: int | None = 0
    unsupported: str | None = Field("", description="What the question needs that these fields cannot do, or null.")

    @model_validator(mode="after")
    def _nulls_to_defaults(self):
        for name, field in type(self).model_fields.items():
            if getattr(self, name) is None:
                object.__setattr__(self, name, field.default)
        return self


# ---------- project context for the prompt ----------

def _rows(db, sql, **params):
    return list(db._execute(sql, parameters=params))


def project_values(db, project_id: int) -> dict:
    """People, roles, milestones, categories and task titles of this project (people = anyone on a task)."""
    people = _rows(db, "SELECT u.id, u.first_name, u.last_name FROM planz_users u WHERE u.id IN "
                       "(SELECT assigned_to FROM planz_tasks WHERE project_id = :p AND deleted = 0)", p=project_id)
    collab_ids = set()
    for r in _rows(db, "SELECT collaborators FROM planz_tasks WHERE project_id = :p AND deleted = 0 "
                       "AND collaborators IS NOT NULL", p=project_id):
        collab_ids |= {int(x) for x in str(r["collaborators"]).split(",") if x.strip().isdigit()}
    known = {r["id"] for r in people}
    for uid in sorted(collab_ids - known):
        people += _rows(db, "SELECT id, first_name, last_name FROM planz_users WHERE id = :u", u=uid)
    names = {r["id"]: " ".join(p for p in (r["first_name"], r["last_name"]) if p) for r in people}
    milestones = _rows(db, "SELECT id, title, due_date FROM planz_milestones WHERE project_id = :p AND deleted = 0",
                       p=project_id)
    roles = _rows(db, "SELECT rp.user_id, r.id, r.title FROM planz_roles_in_project rp "
                      "JOIN planz_roles r ON r.id = rp.role_id")
    return {
        "people": names,
        "roles": {r["title"]: r["id"] for r in roles if r["user_id"] in names and r["title"]},
        "milestones": {r["title"]: r["id"] for r in milestones},
        # Shown beside each milestone so "ngay cuoi" / "hom an hoi" read as a date instead of a question back.
        "milestone_dates": {r["title"]: str(r["due_date"])[:10] for r in milestones if r.get("due_date")},
        "categories": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_budgets WHERE project_id = :p", p=project_id)},
        "tasks": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_tasks WHERE project_id = :p AND deleted = 0", p=project_id)},
        "expenses": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_expenses WHERE project_id = :p", p=project_id)},
    }


def calendar(today: dt.date) -> dict:
    week_start = today - dt.timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    next_month = (month_start + dt.timedelta(days=32)).replace(day=1)
    last_month_end = month_start - dt.timedelta(days=1)
    return {"today": today.isoformat(), "weekday": today.strftime("%A"),
            "week_start": week_start.isoformat(), "week_end": (week_start + dt.timedelta(days=6)).isoformat(),
            "next_start": (week_start + dt.timedelta(days=7)).isoformat(),
            "next_end": (week_start + dt.timedelta(days=13)).isoformat(),
            "month_start": month_start.isoformat(), "month_end": (next_month - dt.timedelta(days=1)).isoformat(),
            "last_month_start": last_month_end.replace(day=1).isoformat(),
            "last_month_end": last_month_end.isoformat()}


def today_of(db) -> dt.date:
    """The database's date, so answers agree with NOW() in SQL (and with a test database's fixed clock)."""
    try:
        value = list(db._execute("SELECT NOW() AS now"))[0]["now"]
        return value.date() if isinstance(value, dt.datetime) else dt.date.fromisoformat(str(value)[:10])
    except Exception as e:  # fall back to the machine clock, and say so
        logger.warning("Could not read NOW() from the database (%s); using the local date", e)
        return dt.date.today()


def prompt_text(values: dict, today: dt.date) -> str:
    def join(items, cap=None):
        items = list(items)
        more = f" (+{len(items) - cap} more)" if cap and len(items) > cap else ""
        return "; ".join(items[:cap] if cap else items) + more if items else "(none)"
    return PROMPT.format(**calendar(today), people=join(values["people"].values()), roles=join(values["roles"]),
                         milestones=join(f"{t} ({values.get('milestone_dates', {})[t]})"
                                                       if t in values.get("milestone_dates", {}) else t
                                                       for t in values["milestones"]), categories=join(values["categories"]),
                         tasks=join(values["tasks"], MAX_TITLES_IN_PROMPT))


# ---------- matching what the model wrote to this project's values ----------

def _tokens(text: str) -> list:
    return re.findall(r"[a-z0-9]+", normalize_text(text))


def match_one(text: str, options: dict) -> tuple:
    """(id, label, note) for one label in options (label -> id); accents and case ignored."""
    want = " ".join(_tokens(text))
    if not want:
        return None, None, None
    exact = [label for label in options if " ".join(_tokens(label)) == want]
    if exact:
        return options[exact[0]], exact[0], None
    hits = [label for label in options if re.search(rf"\b{re.escape(want)}s?\b", " ".join(_tokens(label)))]
    if not hits and want.endswith("s"):  # 'planners' for the role 'Planner'
        hits = [label for label in options if re.search(rf"\b{re.escape(want[:-1])}\b", " ".join(_tokens(label)))]
    if len(hits) == 1:
        return options[hits[0]], hits[0], None
    if len(hits) > 1:
        return None, None, f"'{text}' could be {', '.join(sorted(hits))}. Ask which one."
    return None, None, f"No match in this event for '{text}'. Known: {', '.join(sorted(options)) or 'none'}."


def match_person(text: str, people: dict) -> tuple:
    """(id, name, note); people maps id -> full name. A first name shared by two people asks back."""
    by_name = {name: uid for uid, name in people.items()}
    found_id, label, note = match_one(text, by_name)
    if found_id is not None or note and "could be" in note:
        return found_id, label, note
    # 'anh Minh', 'chi Linh': drop Vietnamese forms of address and try again
    words = [w for w in _tokens(text) if w not in ("anh", "chi", "em", "co", "chu", "ban", "ms", "mr", "mrs")]
    if words and words != _tokens(text):
        return match_one(" ".join(words), by_name)
    return found_id, label, note


def match_titles(text: str, options: dict) -> tuple:
    """(ids, labels, note) of titles that contain the meaningful words of text; best overlap wins."""
    words = [w for w in _tokens(text) if w not in STOP_WORDS] or _tokens(text)
    if not words:
        return [], [], None
    scored = []
    for label, oid in options.items():
        have = set(_tokens(label))
        hit = sum(any(h == w or (len(w) >= 4 and h.startswith(w)) for h in have) for w in words)
        if hit:
            scored.append((hit / len(words), label, oid))
    if not scored:
        return [], [], f"No title in this event matches '{text}'."
    best = max(s for s, _, _ in scored)
    if best < 0.5:
        return [], [], f"No title in this event matches '{text}' well."
    keep = [(label, oid) for s, label, oid in scored if s == best]
    return [oid for _, oid in keep], [label for label, _ in keep], None


# ---------- SQL ----------

def _categories(spec_value: str, values: dict, resolve, p: dict) -> str:
    """'Venue | Decoration' -> 'IN (:c0, :c1)'; one value -> '= :c0'."""
    parts = [x.strip() for x in re.split(r"\s*\|\s*", spec_value) if x.strip()]
    ids = [resolve("category", x, values["categories"]) for x in parts]
    p.update({f"c{i}": cid for i, cid in enumerate(ids)})
    return "IN (" + ", ".join(f":c{i}" for i in range(len(ids))) + ")"


def _date(value: str) -> str | None:
    try:
        return dt.date.fromisoformat(value.strip()[:10]).isoformat() if value and value.strip() else None
    except ValueError:
        return None


class Unresolved(ValueError):
    """A name or title the project does not have, or one that matches several; the message says which."""


def build(spec: QuerySpec, values: dict, *, project_id: int, user_id, workspace_link: str) -> dict:
    """Returns {sql, params, matched, columns_note}. Raises Unresolved for names it cannot place."""
    p = {"project_id": project_id, "link": workspace_link or ""}
    matched = {}

    def resolve(kind, text, options, fn=match_one):
        found_id, label, note = fn(text, options)
        if found_id is None:
            raise Unresolved(note or f"No {kind} '{text}' in this event.")
        matched[kind] = label
        return found_id

    def person_id():
        person = spec.person.strip()
        if not person:
            return None
        # Checked before accents are stripped: 'm\u00ecnh' is the user asking, 'Minh' is a name.
        if person.lower() in SELF_VALUES:
            if user_id is None:
                raise Unresolved("The user asking is not known, so 'my' cannot be answered.")
            matched["person"] = "the user asking"
            return user_id
        return resolve("person", person, values["people"], match_person)

    subject = spec.subject
    if subject == "event":
        return {"sql": "SELECT title, description, start_date, deadline FROM planz_projects WHERE id = :project_id",
                "params": p, "matched": matched}

    if subject == "tasks":
        conds = ["t.project_id = :project_id", "t.deleted = 0"]
        uid = person_id()
        if uid is not None:
            p["uid"], p["uid_text"] = uid, str(uid)
            conds.append({"assignee": "t.assigned_to = :uid",
                          "collaborator": "(FIND_IN_SET(:uid_text, t.collaborators) > 0 AND t.assigned_to <> :uid)"}
                         .get(spec.person_part, "(t.assigned_to = :uid OR FIND_IN_SET(:uid_text, t.collaborators) > 0)"))
        if spec.status != "any":
            conds.append(STATUS_SQL[spec.status])
        if spec.milestone.strip():
            p["mid"] = resolve("milestone", spec.milestone, values["milestones"])
            conds.append("t.milestone_id = :mid")
        if spec.category.strip():
            conds.append("t.budget_id " + _categories(spec.category, values, resolve, p))
        if spec.priority != "any":
            conds.append(f"t.priority_id = {PRIORITY_ID[spec.priority]}")
        if spec.missing:
            conds.append(MISSING_SQL[spec.missing])
        if spec.text.strip():
            ids, labels, note = match_titles(spec.text, values["tasks"])
            if not ids:
                raise Unresolved(note)
            matched["tasks"] = labels
            p.update({f"t{i}": tid for i, tid in enumerate(ids)})
            conds.append("t.id IN (" + ", ".join(f":t{i}" for i in range(len(ids))) + ")")
        column = {"deadline": "t.deadline", "completed": "t.status_changed_at", "created": "t.created_date"}[spec.date_field]
        if spec.date_field == "completed":
            conds.append("t.status_id = 3")
        if (d := _date(spec.date_from)):
            p["dfrom"] = d
            conds.append(f"DATE({column}) >= :dfrom")
        if (d := _date(spec.date_to)):
            p["dto"] = d
            conds.append(f"DATE({column}) <= :dto")
        where = " AND ".join(conds)
        if spec.measure in ("count", "total"):
            group = {"person": ("COALESCE(CONCAT(u.first_name, ' ', u.last_name), 'Unassigned')",
                                "LEFT JOIN planz_users u ON u.id = t.assigned_to"),
                     "status": (STATUS_NAME, ""),
                     "milestone": ("COALESCE(m.title, 'No milestone')", "LEFT JOIN planz_milestones m ON m.id = t.milestone_id"),
                     "category": ("COALESCE(b.title, 'No category')", "LEFT JOIN planz_budgets b ON b.id = t.budget_id")}
            if spec.group_by in group:
                expr, join = group[spec.group_by]
                order = "ASC" if spec.order == "smallest" else "DESC"
                limit = f" LIMIT {min(spec.limit, MAX_ROWS)}" if spec.limit > 0 else ""
                sql = (f"SELECT {expr} AS {spec.group_by}, COUNT(*) AS tasks, SUM(t.status_id = 3) AS done,"
                       f" SUM(t.status_id IN (1, 2)) AS open FROM planz_tasks t {join} WHERE {where}"
                       f" GROUP BY {expr} ORDER BY tasks {order}{limit}")
            else:
                sql = (f"SELECT COUNT(*) AS tasks, SUM(t.status_id = 3) AS done, SUM(t.status_id IN (1, 2)) AS open,"
                       f" SUM({LATE}) AS late FROM planz_tasks t WHERE {where}")
            return {"sql": sql, "params": p, "matched": matched}
        order = {"latest": "t.deadline DESC", "newest": "t.created_date DESC", "oldest": "t.created_date ASC"}.get(
            spec.order, "t.deadline IS NULL, t.deadline ASC")
        if spec.date_field == "completed" and spec.order in ("latest", "soonest"):
            order = f"t.status_changed_at {'DESC' if spec.order == 'latest' else 'ASC'}"
        limit = min(spec.limit, MAX_ROWS) if spec.limit > 0 else MAX_ROWS
        sql = ("SELECT t.title, t.deadline, " + STATUS_NAME + " AS status, t.status_changed_at AS done_at,"
               " CONCAT(u.first_name, ' ', u.last_name) AS assignee, t.collaborators, m.title AS milestone,"
               " b.title AS category, CASE t.priority_id WHEN 1 THEN 'low' WHEN 2 THEN 'medium' WHEN 3 THEN 'high'"
               " END AS priority, t.description, CONCAT(:link, t.id) AS task_link FROM planz_tasks t"
               " LEFT JOIN planz_users u ON u.id = t.assigned_to LEFT JOIN planz_milestones m ON m.id = t.milestone_id"
               f" LEFT JOIN planz_budgets b ON b.id = t.budget_id WHERE {where} ORDER BY {order} LIMIT {limit}")
        return {"sql": sql, "params": p, "matched": matched}

    if subject == "expenses":
        conds = ["e.project_id = :project_id"]
        if spec.category.strip():
            conds.append("e.budget_id " + _categories(spec.category, values, resolve, p))
        if spec.missing == "category":
            conds.append("e.budget_id = 0")
        if spec.text.strip():
            ids, labels, note = match_titles(spec.text, values["expenses"])
            if not ids:
                raise Unresolved(note)
            matched["expenses"] = labels
            p.update({f"e{i}": eid for i, eid in enumerate(ids)})
            conds.append("e.id IN (" + ", ".join(f":e{i}" for i in range(len(ids))) + ")")
        if (d := _date(spec.date_from)):
            p["dfrom"] = d
            conds.append("DATE(e.expense_date) >= :dfrom")
        if (d := _date(spec.date_to)):
            p["dto"] = d
            conds.append("DATE(e.expense_date) <= :dto")
        if spec.min_amount and spec.min_amount > 0:
            p["amin"] = spec.min_amount
            conds.append("e.amount > :amin")
        where = " AND ".join(conds)
        if spec.measure in ("count", "total"):
            group = {"category": "COALESCE(b.title, 'No category')", "month": "DATE_FORMAT(e.expense_date, '%Y-%m')"}
            if spec.group_by in group:
                expr = group[spec.group_by]
                order = "ASC" if spec.order == "smallest" else "DESC"
                sql = (f"SELECT {expr} AS {spec.group_by}, SUM(e.amount) AS total, COUNT(*) AS expenses,"
                       f" {CURRENCY} AS currency FROM planz_expenses e LEFT JOIN planz_budgets b ON b.id = e.budget_id"
                       f" WHERE {where} GROUP BY {expr} ORDER BY total {order}")
            else:
                sql = (f"SELECT COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS expenses, {CURRENCY} AS currency"
                       f" FROM planz_expenses e WHERE {where}")
            return {"sql": sql, "params": p, "matched": matched}
        order = {"smallest": "e.amount ASC", "newest": "e.expense_date DESC", "latest": "e.expense_date DESC",
                 "oldest": "e.expense_date ASC", "soonest": "e.expense_date ASC"}.get(spec.order, "e.amount DESC")
        limit = min(spec.limit, MAX_ROWS) if spec.limit > 0 else MAX_ROWS
        sql = (f"SELECT e.title, e.amount, e.expense_date, COALESCE(b.title, 'No category') AS category,"
               f" {CURRENCY} AS currency FROM planz_expenses e LEFT JOIN planz_budgets b ON b.id = e.budget_id"
               f" WHERE {where} ORDER BY {order} LIMIT {limit}")
        return {"sql": sql, "params": p, "matched": matched}

    if subject == "budgets":
        spent = "COALESCE((SELECT SUM(e.amount) FROM planz_expenses e WHERE e.budget_id = b.id AND e.project_id = :project_id), 0)"
        if spec.measure == "total" and not spec.category.strip():
            sql = ("SELECT (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id) AS total_budget,"
                   " (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses WHERE project_id = :project_id) AS total_spent,"
                   " (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id) -"
                   " (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses WHERE project_id = :project_id) AS remaining,"
                   f" {CURRENCY} AS currency")
            return {"sql": sql, "params": p, "matched": matched}
        conds = ["b.project_id = :project_id"]
        if spec.category.strip():
            conds.append("b.id " + _categories(spec.category, values, resolve, p))
        if spec.over_budget:
            conds.append(f"{spent} > b.budget")
        if spec.unused:
            conds.append(f"{spent} = 0")
        order = {"smallest": "remaining ASC", "largest": "spent DESC"}.get(spec.order, "b.budget DESC")
        limit = f" LIMIT {min(spec.limit, MAX_ROWS)}" if spec.limit > 0 else ""
        sql = (f"SELECT b.title AS category, b.budget, {spent} AS spent, b.budget - {spent} AS remaining,"
               f" {CURRENCY} AS currency FROM planz_budgets b WHERE {' AND '.join(conds)} ORDER BY {order}{limit}")
        return {"sql": sql, "params": p, "matched": matched}

    if subject == "people":
        conds, part = [], ""
        on_project = ("(u.id IN (SELECT assigned_to FROM planz_tasks WHERE project_id = :project_id AND deleted = 0)"
                      " OR u.id IN ({ids}))").format(ids=", ".join(str(i) for i in values["people"]) or "0")
        conds.append(on_project)
        if spec.role.strip():
            p["rid"] = resolve("role", spec.role, values["roles"])
            conds.append("rp.role_id = :rid")
        if spec.text.strip():
            ids, labels, note = match_titles(spec.text, values["tasks"])
            if len(ids) != 1:
                raise Unresolved(note or f"'{spec.text}' could be {', '.join(labels)}. Ask which task.")
            matched["task"] = labels[0]
            p["tid"], p["tid_text"] = ids[0], str(ids[0])
            conds.append("(u.id = (SELECT assigned_to FROM planz_tasks WHERE id = :tid AND project_id = :project_id)"
                         " OR FIND_IN_SET(u.id, (SELECT collaborators FROM planz_tasks WHERE id = :tid"
                         " AND project_id = :project_id)) > 0)")
            part = (", CASE WHEN u.id = (SELECT assigned_to FROM planz_tasks WHERE id = :tid AND project_id = :project_id)"
                    " THEN 'assignee' ELSE 'collaborator' END AS part")
        sql = (f"SELECT u.first_name, u.last_name, COALESCE(r.title, 'No role') AS role{part} FROM planz_users u"
               " LEFT JOIN planz_roles_in_project rp ON rp.user_id = u.id LEFT JOIN planz_roles r ON r.id = rp.role_id"
               f" WHERE {' AND '.join(conds)} ORDER BY u.first_name")
        if spec.measure == "count":
            sql = f"SELECT COUNT(*) AS people FROM ({sql}) x"
        return {"sql": sql, "params": p, "matched": matched}

    if subject == "milestones":
        conds = ["m.project_id = :project_id", "m.deleted = 0"]
        if spec.milestone.strip():
            p["mid"] = resolve("milestone", spec.milestone, values["milestones"])
            conds.append("m.id = :mid")
        if (d := _date(spec.date_from)):
            p["dfrom"] = d
            conds.append("DATE(m.due_date) >= :dfrom")
        if (d := _date(spec.date_to)):
            p["dto"] = d
            conds.append("DATE(m.due_date) <= :dto")
        order = "DESC" if spec.order == "latest" else "ASC"
        limit = f" LIMIT {min(spec.limit, MAX_ROWS)}" if spec.limit > 0 else ""
        sql = ("SELECT m.title, m.due_date, COUNT(t.id) AS tasks, COALESCE(SUM(t.status_id = 3), 0) AS done,"
               f" COALESCE(SUM({LATE}), 0) AS late FROM planz_milestones m"
               " LEFT JOIN planz_tasks t ON t.milestone_id = m.id AND t.deleted = 0"
               f" WHERE {' AND '.join(conds)} GROUP BY m.id, m.title, m.due_date ORDER BY m.due_date {order}{limit}")
        return {"sql": sql, "params": p, "matched": matched}

    raise ValueError(f"subject {subject!r} has no query; use text-to-SQL")


def run(spec: QuerySpec, db, values: dict, *, project_id: int, user_id, workspace_link: str) -> dict:
    """Build and run. Returns {sql, params, rows, matched, note}; note is set (rows empty) for an unresolved name."""
    try:
        built = build(spec, values, project_id=project_id, user_id=user_id, workspace_link=workspace_link)
    except Unresolved as e:
        return {"sql": None, "params": {}, "rows": [], "matched": {}, "note": str(e)}
    rows = [dict(r) for r in db._execute(built["sql"], parameters=built["params"])]
    names = values["people"]
    for r in rows:
        # collaborators are stored as an id list; show names
        if "collaborators" in r:
            ids = [int(x) for x in str(r["collaborators"] or "").split(",") if x.strip().isdigit()]
            r["collaborators"] = ", ".join(names.get(i, f"user {i}") for i in ids) or None
        if "description" in r and len(rows) > 5:
            r.pop("description")  # long lists: titles are enough; one task: its notes may hold the answer
    return {**built, "rows": rows, "note": None}
