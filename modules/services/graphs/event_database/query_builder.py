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
import difflib
import logging
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from utils.vn_parsing import normalize_text

from .sql_guard import role_scope

logger = logging.getLogger(__name__)

MAX_ROWS = 50
# A count this small is answered with the rows themselves: "any overdue task nobody took?" got "there are 2".
SMALL_COUNT = 10
MAX_TITLES_IN_PROMPT = 200
STATUS_NAME = ("CASE WHEN t.deleted = 1 THEN 'deleted' WHEN t.status_id = 1 THEN 'to do' WHEN t.status_id = 2"
               " THEN 'in progress' WHEN t.status_id = 3 THEN 'done' ELSE 'other' END")
# The tasks one person leads and the ones they only help on, beside a count of both together.
LEAD_HELP = ", SUM(t.assigned_to = :uid) AS leads, SUM(t.assigned_to <> :uid) AS helps"
PRIORITY_ID = {"low": 1, "medium": 2, "high": 3}
LATE = ("(t.deadline <= NOW() AND (t.status_id IN (1, 2) OR "
        "(t.status_id = 3 AND t.status_changed_at > t.deadline)))")
STATUS_SQL = {"todo": "t.status_id = 1", "in_progress": "t.status_id = 2", "done": "t.status_id = 3",
              "open": "t.status_id IN (1, 2)", "late": LATE,
              "overdue": "(t.status_id IN (1, 2) AND t.deadline <= NOW())",
              "done_late": "(t.status_id = 3 AND t.status_changed_at > t.deadline)",
              "done_on_time": "(t.status_id = 3 AND t.deadline IS NOT NULL AND t.status_changed_at <= t.deadline)"}
MISSING_SQL = {"assignee": "t.assigned_to = 0", "deadline": "t.deadline IS NULL",
               "category": "t.budget_id = 0", "milestone": "t.milestone_id = 0",
               "collaborators": "(t.collaborators IS NULL OR t.collaborators = '')"}
# The rules above as text for the SQL writer (prompt.QUERY_PROMPT), so text-to-SQL and the builder read the
# data the same way. It wrote "budget_id IS NOT NULL" for "has a category" and OR for "both of us".
DATA_RULES = f"""
Data rules of this database (t = planz_tasks, e = planz_expenses):
- Not finished (open): {STATUS_SQL['open']}. Done: {STATUS_SQL['done']}.
- Overdue: {STATUS_SQL['overdue']}. Finished late: {STATUS_SQL['done_late']}.
- "Not set" is stored as 0, not NULL: nobody assigned is {MISSING_SQL['assignee']}; no category is budget_id = 0
  (tasks and expenses), so "has a category" is budget_id <> 0; no milestone is {MISSING_SQL['milestone']}.
  Only a missing deadline is NULL ({MISSING_SQL['deadline']}).
- A person's tasks are the ones they are assigned to OR collaborate on:
  (t.assigned_to = <id> OR FIND_IN_SET(<id>, t.collaborators) > 0). "Responsible for / assigned to" is
  t.assigned_to = <id> alone; "only helping" is FIND_IN_SET(<id>, t.collaborators) > 0 AND t.assigned_to <> <id>.
- Two people on the same task ("X and I are both on"): one such condition per person, joined with AND.
- Rows the user leaves out ("not counting the rehearsal"): AND title NOT LIKE '%word%'.
- Use the user ids given in the context below; do not look a person up by name in a subquery.
"""
CURRENCY = ("COALESCE((SELECT currency_symbol FROM planz_currency WHERE project_id = :project_id LIMIT 1), "
            "(SELECT setting_value FROM planz_settings WHERE setting_name = 'currency_symbol'))")
SELF_VALUES = ("me", "my", "i", "myself", "t\u00f4i", "toi", "tui", "m\u00ecnh", "em")
STOP_WORDS = {"viec", "cong", "task", "the", "a", "an", "of", "for", "cai", "vu", "ben", "phan", "khoan", "chi",
              "tien", "cho", "va", "and", "to", "hom", "le", "nhung", "cac"}

PROMPT = """Turn the user's question about their event into a query spec. Code runs it; you only fill fields.

Today is {today} ({weekday}). This week: {week_start} to {week_end}. Next week: {next_start} to {next_end}. A week ago: {week_ago}.
This month: {month_start} to {month_end}. Last month: {last_month_start} to {last_month_end}.

This event's data (copy values exactly as listed; never invent one):
People: {people}
Roles: {roles}
Milestones: {milestones}
Budget categories: {categories}
Task titles: {tasks}

subject: what the answer lists or counts.
- tasks: tasks, deadlines, who does what, progress. "my tasks" -> person 'me'. Deleted tasks are never in a
  list or a count unless status is deleted, so "not counting deleted ones" needs no field.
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
- group_by: person (assignee), collaborator (counts per helper), status, milestone, category or day (deadline
  date) for tasks; category or month for expenses. With count or total. Person groups show done, in progress
  and to do per person.
- person: 'me' for the user asking (em, minh, toi, I, me): write 'me', never the asking user's own name. Or a
  name from People as the user wrote it.
- person_words: whenever person is the user asking, the exact words of the message that say the user means
  their own tasks or rows ("viec cua em", "minh con viec gi", "my tasks", "am I on"), copied as written;
  else empty.
- person_part: assignee (phu trach, responsible), collaborator (helping, lam cung, phu: on the task but not
  its assignee, so "helping with but not owning" is this value alone), not_assignee (tasks
  where that person is not the one responsible, "ko phai toi phu trach chinh"), or any (default).
- also_person (tasks): a second person who must be on the same task as person, as assignee or helper
  ("tasks Khoa and I are both on" -> person me, also_person Khoa).
- status: todo, in_progress, done, open (not done), overdue (not done and past deadline), late (overdue or
  done after the deadline), done_late, done_on_time, deleted (tasks removed from the event; only this status
  shows them).
- milestone: one value from the list above.
- category: one value from the list, or several joined with ' | ' ("venue and decor together"). Also filters
  tasks and expenses. A word for a kind of work or an area of the event ("the tech side", "catering",
  "ben in an") is a category even when it is not the category's exact name: pick the one whose name covers
  it. text is only for words of a task's or an expense's own title.
- priority: low, medium, high.
- role: one value from Roles, or several joined with ' | '. For people: who has that role. For tasks: the
  tasks of the people with that role ("viec cua ben decor", "what is the photo team working on"). A team, a
  department or a side of the company ("HR", "media team", "ben truyen thong", "ben nha cung cap") is the
  role or roles whose titles cover it, in any language ("HR" = the roles with "Nhan su"): all of them joined
  with ' | ', never text, and no question back about which of them.
- text: the few words of a task or expense title the user means ("vu thiep" -> a title with 'thiep'). When no
  title has them, code searches task descriptions for the same words.
- not_text (tasks, expenses): the few words of a title to LEAVE OUT ("all rehearsal tasks except the full
  run-through" -> not_text "full run-through").
- date_from, date_to: YYYY-MM-DD, inclusive, from the dates above. For tasks they filter date_field.
- date_field (tasks): deadline (default), completed, created.
- missing (tasks): assignee, deadline, category, milestone, collaborators (nobody helping).
- min_amount, max_amount (expenses): amounts above / below this, in plain units ("20tr" = 20000000).
- order: soonest/latest (by date), largest/smallest (by amount or count), newest/oldest. limit: top N.
- unsupported: anything the question needs that these fields cannot do even with a second spec (three or
  more figures, an arithmetic what-if, a condition between two columns). Then still fill what you can.
  Two figures to compare, add up or divide are NOT unsupported: they are two specs (see spec2). Never
  write here something a field above already does.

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
- "how many tasks does each person have" -> subject tasks, measure count, group_by person
- "who has the most overdue tasks" -> subject tasks, measure count, group_by person, status overdue,
  order largest, limit 1
- "what is my next deadline" -> subject tasks, person me, status open, order soonest, limit 1
- "which tasks are more than a week late" -> subject tasks, status overdue, date_to = a week ago
- "how many tasks were finished on time" -> subject tasks, measure count, status done_on_time
- "who has not finished a single task" -> subject tasks, measure count, group_by person (rows with done 0)
- "how many tasks does each person help on" -> subject tasks, measure count, group_by collaborator
- "do any deadlines fall on the same day" -> subject tasks, measure count, group_by day (days with 2+ tasks)
- "which catering tasks are not mine" -> subject tasks, category <catering>, person me, person_part not_assignee
- "tasks nobody is helping with" -> subject tasks, missing collaborators
- "how many tasks were deleted" -> subject tasks, measure count, status deleted
- "how much did the cake cost" / "how much extra did the change cost" -> subject expenses, text "cake" (money
  is in expenses; a task list also shows expenses whose titles match it)
- "payments under 2 million" -> subject expenses, measure count, max_amount 2000000
- "con duoc 100tr k" / "con 2 cu ko" (is that much money still left?) -> subject budgets, measure total
- "muc thiep con bao nhieu" -> subject budgets, category <Thiep...>
- "tong tien cuoi tru het khoan da chi" -> subject budgets, measure total
{one_item}
Vietnamese: viec = task, khoan chi = expense, hang muc = category, ngan sach = budget, cot moc = milestone,
qua han / tre han (still open) = overdue, tre (incl. done after the deadline) = late, xong = done,
chua xong / con (about tasks) = open, con / con lai / du / am (about money) = remaining budget (subject budgets),
coc = deposit, tr / cu = million, k = thousand, ks = khach san (hotel), nh = nha hang (restaurant),
phat sinh = extra cost, ho / giup / dum + a pronoun = "for me" (a request, not "my tasks").
"""


class QuerySpec(BaseModel):
    # Nullable everywhere: a JSON schema makes the model write every key, and small models fill a field with
    # noise unless null is allowed; nulls become the defaults below.
    subject: Literal["tasks", "expenses", "budgets", "people", "milestones", "event", "none"]
    measure: Literal["list", "count", "total"] | None = "list"
    group_by: Literal["", "person", "collaborator", "status", "milestone", "category", "month", "day"] | None = ""
    # Written before person so the model looks for the words before it sets 'me'. A note only: it is left
    # empty too often to be a check, so code settles the filter with a question of its own (WHOSE_PROMPT).
    person_words: str | None = Field("", description=(
        "When person is the user asking: the exact words of the message that say the user asks about their own "
        "tasks or rows, copied as written. Empty for any other person and when no words say so."))
    person: str | None = ""
    person_part: Literal["any", "assignee", "collaborator", "not_assignee"] | None = "any"
    also_person: str | None = ""
    status: Literal["any", "todo", "in_progress", "done", "open", "overdue", "late", "done_late", "done_on_time",
                    "deleted"] | None = "any"
    milestone: str | None = ""
    category: str | None = ""
    priority: Literal["any", "low", "medium", "high"] | None = "any"
    role: str | None = ""
    text: str | None = ""
    not_text: str | None = ""
    date_from: str | None = ""
    date_to: str | None = ""
    date_field: Literal["deadline", "completed", "created"] | None = "deadline"
    missing: Literal["", "assignee", "deadline", "category", "milestone", "collaborators"] | None = ""
    over_budget: bool | None = False
    unused: bool | None = False
    min_amount: float | None = 0
    max_amount: float | None = 0
    order: Literal["", "soonest", "latest", "largest", "smallest", "newest", "oldest"] | None = ""
    limit: int | None = 0
    unsupported: str | None = Field("", description="What the question needs that these fields cannot do, or null.")

    @model_validator(mode="after")
    def _nulls_to_defaults(self):
        for name, field in type(self).model_fields.items():
            if getattr(self, name) is None:
                object.__setattr__(self, name, field.default)
        if self.text.strip() and self.text.strip().lower() == self.not_text.strip().lower():
            # the title to leave out copied into both fields would return nothing: it is only left out
            object.__setattr__(self, "text", "")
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
    # Roles of this project's people only, and of this project when the table says which project a role
    # is for: read whole, the table brought every project's assignments into memory and into the prompt.
    by_project = role_scope(db, "rp", "p")
    ids = ", ".join(str(int(i)) for i in sorted(names))   # ids read from the database above
    roles = _rows(db, "SELECT rp.user_id, r.id, r.title FROM planz_roles_in_project rp "
                      f"JOIN planz_roles r ON r.id = rp.role_id WHERE rp.user_id IN ({ids}){by_project}",
                  **({"p": project_id} if by_project else {})) if ids else []
    return {
        "people": names,
        "roles": {r["title"]: r["id"] for r in roles if r["user_id"] in names and r["title"]},
        # for the queries build() writes: " AND rp.project_id = :project_id", or "" when there is no such column
        "role_scope": role_scope(db, "rp", "project_id"),
        "milestones": {r["title"]: r["id"] for r in milestones},
        # Shown beside each milestone so "ngay cuoi" / "hom an hoi" read as a date instead of a question back.
        "milestone_dates": {r["title"]: str(r["due_date"])[:10] for r in milestones if r.get("due_date")},
        "categories": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_budgets WHERE project_id = :p", p=project_id)},
        "tasks": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_tasks WHERE project_id = :p AND deleted = 0", p=project_id)},
        # Not shown in the prompt; "is that task still there" / "how many were deleted" need them.
        "deleted_tasks": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_tasks WHERE project_id = :p AND deleted = 1", p=project_id)},
        "expenses": {r["title"]: r["id"] for r in _rows(
            db, "SELECT id, title FROM planz_expenses WHERE project_id = :p", p=project_id)},
    }


def calendar(today: dt.date) -> dict:
    week_start = today - dt.timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    next_month = (month_start + dt.timedelta(days=32)).replace(day=1)
    last_month_end = month_start - dt.timedelta(days=1)
    return {"today": today.isoformat(), "weekday": today.strftime("%A"),
            "week_ago": (today - dt.timedelta(days=7)).isoformat(),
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


# Questions about one item, as spec examples. The chat's action step leaves them out: there such a question is
# the lookup action (search by words and meaning, chat_action.py). The older flow has no lookup and keeps them.
ONE_ITEM_EXAMPLES = """- "when is the cake tasting due" -> subject tasks, text "cake tasting"
- "who helps with the seating plan" -> subject people, text "seating plan"
- "is the fireworks task still there / was it deleted" -> subject tasks, text "fireworks" (deleted tasks show
  status deleted)
- "dat in bao nhieu thiep" (a quantity written in a task, even right after a money question) -> subject tasks,
  text "in thiep"; budgets only answer money
"""


# Shown in place of the task titles when the caller leaves them out (the chat's action step does: what the
# message points to is already found by grounding, and 200 titles were most of the prompt).
NO_TITLES = ("(not listed: put the user's words for a task in text; code matches them against titles and notes,"
             " and the lines under \"What the message may point to\" show the titles it found)")


def prompt_text(values: dict, today: dt.date, one_item: bool = True, titles: int = MAX_TITLES_IN_PROMPT) -> str:
    """titles: how many task titles to list (0 = none, see NO_TITLES)."""
    def join(items, cap=None):
        items = list(items)
        more = f" (+{len(items) - cap} more)" if cap and len(items) > cap else ""
        return "; ".join(items[:cap] if cap else items) + more if items else "(none)"
    return PROMPT.format(**calendar(today), one_item=ONE_ITEM_EXAMPLES if one_item else "",
                         people=join(values["people"].values()), roles=join(values["roles"]),
                         milestones=join(f"{t} ({values.get('milestone_dates', {})[t]})"
                                                       if t in values.get("milestone_dates", {}) else t
                                                       for t in values["milestones"]), categories=join(values["categories"]),
                         tasks=join(values["tasks"], titles) if titles > 0 else NO_TITLES)


# ---------- matching what the model wrote to this project's values ----------

def _tokens(text: str) -> list:
    return re.findall(r"[a-z0-9]+", normalize_text(text))


def _label_hits(want: str, labels) -> list:
    """Labels that hold the words of want (already normalized) as whole words."""
    hits = [label for label in labels if re.search(rf"\b{re.escape(want)}s?\b", " ".join(_tokens(label)))]
    if not hits and want.endswith("s"):  # 'planners' for the role 'Planner'
        hits = [label for label in labels if re.search(rf"\b{re.escape(want[:-1])}\b", " ".join(_tokens(label)))]
    return hits


NEAR_RATIO = 0.75   # 'Mia' for 'Mai', 'catring' for 'Catering'; lower starts to pair unrelated short names
NEAR_MAX = 3


def near_labels(text: str, labels) -> list:
    """Labels spelled close to text, best first: a typo or a dropped accent mark in a name that matches
    nothing. The whole label and each of its words are compared, so a first name finds a full name."""
    want = " ".join(_tokens(text))
    if len(want) < 3:
        return []
    scored = []
    for label in dict.fromkeys(labels):
        words = _tokens(label)
        best = max([difflib.SequenceMatcher(None, want, " ".join(words)).ratio()]
                   + [difflib.SequenceMatcher(None, want, w).ratio() for w in words if len(w) >= 3])
        if best >= NEAR_RATIO:
            scored.append((best, label))
    return [label for _, label in sorted(scored, key=lambda x: (-x[0], x[1]))[:NEAR_MAX]]


def open_name(kind: str, text: str, options: dict) -> dict | None:
    """What a name that did not resolve could have meant, as data: the rows that share it ("several"), or
    the few spelled close to it ("near"). The chat turns it into options the user picks from (choices.py);
    None when there is nothing to offer. options is label -> id, or id -> full name for people."""
    people = kind in ("person", "also_person")
    labels = sorted(set(options.values())) if people else sorted(options)
    several = people_named(text, options) if people else _label_hits(" ".join(_tokens(text)), labels)
    if len(several) > 1:
        return {"field": kind, "said": text, "how": "several", "candidates": sorted(several)}
    near = [] if several else near_labels(text, labels)
    return {"field": kind, "said": text, "how": "near", "candidates": near} if near else None


def match_one(text: str, options: dict) -> tuple:
    """(id, label, note) for one label in options (label -> id); accents and case ignored."""
    want = " ".join(_tokens(text))
    if not want:
        return None, None, None
    exact = [label for label in options if " ".join(_tokens(label)) == want]
    if exact:
        return options[exact[0]], exact[0], None
    hits = _label_hits(want, options)
    if len(hits) == 1:
        return options[hits[0]], hits[0], None
    if len(hits) > 1:
        return None, None, f"'{text}' could be {', '.join(sorted(hits))}. Ask which one."
    return None, None, f"No match in this event for '{text}'. Known: {', '.join(sorted(options)) or 'none'}."


def people_named(text: str, people: dict) -> list:
    """Full names a spoken name fits, as match_person reads it; [] or one name when nothing is open."""
    words = [w for w in _tokens(text) if w not in ("anh", "chi", "em", "co", "chu", "ban", "ms", "mr", "mrs")]
    want = " ".join(words)
    if not want:
        return []
    names = sorted(set(people.values()))
    exact = [n for n in names if " ".join(_tokens(n)) == want]
    return exact or [n for n in names if re.search(rf"\b{re.escape(want)}\b", " ".join(_tokens(n)))]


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


def match_titles(text: str, options: dict, min_share: float = 0.5, scores: dict | None = None) -> tuple:
    """(ids, labels, note) of titles that contain the meaningful words of text; best overlap wins.

    scores, if given, receives the winning share (1.0 = every word found in the title)."""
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
    if best < min_share:
        return [], [], f"No title in this event matches '{text}' well."
    if scores is not None:
        scores["best"] = best
    keep = [(label, oid) for s, label, oid in scored if s == best]
    return [oid for _, oid in keep], [label for label, _ in keep], None


# ---------- SQL ----------

def _categories(spec_value: str, values: dict, resolve, p: dict) -> str:
    """'Venue | Decoration' -> 'IN (:c0, :c1)'; one value -> '= :c0'."""
    parts = [x.strip() for x in re.split(r"\s*\|\s*", spec_value) if x.strip()]
    ids = [resolve("category", x, values["categories"]) for x in parts]
    p.update({f"c{i}": cid for i, cid in enumerate(ids)})
    return "IN (" + ", ".join(f":c{i}" for i in range(len(ids))) + ")"


def _roles(spec_value: str, values: dict, resolve, p: dict, matched: dict) -> str:
    """'Head of HR | HR officer' -> 'IN (:r0, :r1)'. A team ("HR", "media team") often spans several roles;
    one role of the two left half the team out, and asking which role made the user name the team twice."""
    parts = [x.strip() for x in re.split(r"\s*\|\s*", spec_value) if x.strip()]
    labels = []
    for i, x in enumerate(parts):
        p[f"r{i}"] = resolve("role", x, values["roles"])
        labels.append(matched.get("role"))
    matched["role"] = " | ".join(dict.fromkeys(l for l in labels if l))
    return "IN (" + ", ".join(f":r{i}" for i in range(len(parts))) + ")"


def _date(value: str) -> str | None:
    try:
        return dt.date.fromisoformat(value.strip()[:10]).isoformat() if value and value.strip() else None
    except ValueError:
        return None


def _description_search(text: str, p: dict, note: str | None) -> str:
    """SQL for tasks whose title or description holds every meaningful word of text; Unresolved if none.

    Facts like "who brings the wine" or "arrive at 7am" sit in one task's description, under a title that
    shares no word with the question. The words are matched as typed (MySQL's collation ignores accents).
    """
    words = [w for w in re.findall(r"\w+", text or "") if normalize_text(w) not in STOP_WORDS and len(w) > 1]
    if not words:
        raise Unresolved(note or f"No title in this event matches '{text}'.")
    parts = []
    for i, w in enumerate(words[:4]):
        p[f"w{i}"] = f"%{w}%"
        parts.append(f"(t.title LIKE :w{i} OR t.description LIKE :w{i})")
    return "(" + " AND ".join(parts) + ")"


def _left_out(text: str, options: dict, column: str, prefix: str, p: dict, matched: dict) -> str:
    """The condition that leaves out the rows whose title has the words of not_text. Words no title has are
    an Unresolved, not a silent no-op: the user would read a list they asked to shorten as already shortened."""
    ids, labels, note = match_titles(text, options)
    if not ids:
        raise Unresolved(note or f"Nothing titled '{text}' to leave out.")
    matched["left_out"] = labels
    p.update({f"{prefix}{i}": v for i, v in enumerate(ids)})
    return f"{column} NOT IN (" + ", ".join(f":{prefix}{i}" for i in range(len(ids))) + ")"


class Unresolved(ValueError):
    """A name or title the project does not have, or one that matches several; the message says which.
    open_name carries the candidates as data (see open_name()), when there are any."""

    def __init__(self, message: str, open_name: dict | None = None):
        super().__init__(message)
        self.open_name = open_name


def build(spec: QuerySpec, values: dict, *, project_id: int, user_id, workspace_link: str) -> dict:
    """Returns {sql, params, matched, columns_note}. Raises Unresolved for names it cannot place."""
    p = {"project_id": project_id, "link": workspace_link or ""}
    matched = {}

    def resolve(kind, text, options, fn=match_one):
        found_id, label, note = fn(text, options)
        if found_id is None:
            raise Unresolved(note or f"No {kind} '{text}' in this event.", open_name(kind, text, options))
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
        deleted = spec.status == "deleted"
        titles = values.get("deleted_tasks", {}) if deleted else values["tasks"]
        if spec.text.strip() and not deleted and not match_titles(spec.text, values["tasks"])[0] \
                and match_titles(spec.text, values.get("deleted_tasks", {}))[0]:
            # "is the band task still there": its title is only among deleted tasks, so show it as deleted
            deleted, titles = True, values["deleted_tasks"]
        conds = ["t.project_id = :project_id", "t.deleted = 1" if deleted else "t.deleted = 0"]
        uid = person_id()
        # One person's tasks in both parts ("task cua e", "viec cua Khoa"): the rows say which part the person
        # plays, so the answer gives the tasks they lead and the ones they only help on apart. Given as one
        # list, "13 tasks are yours" was wrong for a user who leads 3 of them.
        split = uid is not None and spec.person_part == "any" and spec.group_by in ("", None)
        if uid is not None:
            p["uid"], p["uid_text"] = uid, str(uid)
            conds.append({"assignee": "t.assigned_to = :uid",
                          "collaborator": "(FIND_IN_SET(:uid_text, t.collaborators) > 0 AND t.assigned_to <> :uid)",
                          "not_assignee": "t.assigned_to <> :uid"}
                         .get(spec.person_part, "(t.assigned_to = :uid OR FIND_IN_SET(:uid_text, t.collaborators) > 0)"))
        if spec.also_person.strip():
            # "tasks Khoa and I are both on": the second person is on the task too, in either part
            other = spec.also_person.strip()
            if other.lower() in SELF_VALUES:
                if user_id is None:
                    raise Unresolved("The user asking is not known, so 'my' cannot be answered.")
                uid2 = user_id
            else:
                uid2 = resolve("also_person", other, values["people"], match_person)
            p["uid2"], p["uid2_text"] = uid2, str(uid2)
            conds.append("(t.assigned_to = :uid2 OR FIND_IN_SET(:uid2_text, t.collaborators) > 0)")
        if spec.role.strip():
            # A team's tasks: the assignee has that role. Only people on this event's tasks hold a role here.
            conds.append("t.assigned_to IN (SELECT rp.user_id FROM planz_roles_in_project rp WHERE rp.role_id "
                         f"{_roles(spec.role, values, resolve, p, matched)}{values.get('role_scope', '')})")
        if spec.status not in ("any", "deleted"):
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
            share = {}
            ids, labels, note = match_titles(spec.text, titles, scores=share)
            if ids:
                matched["tasks"] = labels
                p.update({f"t{i}": tid for i, tid in enumerate(ids)})
                by_title = "t.id IN (" + ", ".join(f":t{i}" for i in range(len(ids))) + ")"
                if share.get("best", 1) < 1 and not deleted:
                    # only some words are in a title ("nha gai 7h"): a description holding all of them counts too
                    try:
                        by_title = f"({by_title} OR {_description_search(spec.text, p, None)})"
                    except Unresolved:
                        pass
                conds.append(by_title)
            else:
                conds.append(_description_search(spec.text, p, note))
                matched["description"] = spec.text
        if spec.not_text.strip():
            conds.append(_left_out(spec.not_text, titles, "t.id", "x", p, matched))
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
                     # one row per helper: a task with three collaborators counts once for each
                     "collaborator": ("CONCAT(u.first_name, ' ', u.last_name)",
                                      "JOIN planz_users u ON FIND_IN_SET(u.id, t.collaborators) > 0"
                                      " AND u.id <> t.assigned_to"),
                     "status": (STATUS_NAME, ""),
                     "milestone": ("COALESCE(m.title, 'No milestone')", "LEFT JOIN planz_milestones m ON m.id = t.milestone_id"),
                     "category": ("COALESCE(b.title, 'No category')", "LEFT JOIN planz_budgets b ON b.id = t.budget_id"),
                     "day": ("DATE(t.deadline)", "")}
            if spec.group_by in group:
                expr, join = group[spec.group_by]
                order = "ASC" if spec.order == "smallest" else "DESC"
                having = ""
                if spec.group_by == "day":
                    conds.append("t.deadline IS NOT NULL")
                    where = " AND ".join(conds)
                    having, order_by = " HAVING COUNT(*) > 1", "day ASC"  # the question is which days are shared
                else:
                    order_by = f"tasks {order}"
                if spec.group_by == "person" and spec.limit > 0:
                    # "who has the most ...": a ranking of people, so tasks with nobody assigned are left out
                    where += " AND t.assigned_to <> 0"
                sql = (f"SELECT {expr} AS {spec.group_by}, COUNT(*) AS tasks, SUM(t.status_id = 3) AS done,"
                       f" SUM(t.status_id = 2) AS in_progress, SUM(t.status_id = 1) AS todo,"
                       f" SUM(t.status_id IN (1, 2)) AS open FROM planz_tasks t {join} WHERE {where}"
                       f" GROUP BY {expr}{having} ORDER BY {order_by}")
                if spec.group_by == "day":
                    sql = sql.replace(" AS open FROM", " AS open, GROUP_CONCAT(t.title) AS titles FROM")
                # LIMIT is applied in run(), keeping ties: two people with 3 overdue tasks are both "the most"
                return {"sql": sql, "params": p, "matched": matched,
                        "top": min(spec.limit, MAX_ROWS) if spec.limit > 0 else 0}
            else:
                sql = (f"SELECT COUNT(*) AS tasks, SUM(t.status_id = 3) AS done, SUM(t.status_id IN (1, 2)) AS open,"
                       f" SUM({LATE}) AS late{LEAD_HELP if split else ''} FROM planz_tasks t WHERE {where}")
            return {"sql": sql, "params": p, "matched": matched}
        order = {"latest": "t.deadline DESC", "newest": "t.created_date DESC", "oldest": "t.created_date ASC"}.get(
            spec.order, "t.deadline IS NULL, t.deadline ASC")
        if spec.date_field == "completed" and spec.order in ("latest", "soonest"):
            order = f"t.status_changed_at {'DESC' if spec.order == 'latest' else 'ASC'}"
        limit = min(spec.limit, MAX_ROWS) if spec.limit > 0 else MAX_ROWS
        part = ""
        if split and spec.limit <= 0:
            part = " CASE WHEN t.assigned_to = :uid THEN 'leads' ELSE 'helps' END AS part,"
            order = f"t.assigned_to <> :uid, {order}"   # the tasks they lead first, and none cut for helped ones
        sql = ("SELECT t.title," + part + " t.deadline, " + STATUS_NAME + " AS status, t.status_changed_at AS done_at,"
               " CONCAT(u.first_name, ' ', u.last_name) AS assignee, t.collaborators, m.title AS milestone,"
               " b.title AS category, CASE t.priority_id WHEN 1 THEN 'low' WHEN 2 THEN 'medium' WHEN 3 THEN 'high'"
               " END AS priority, t.description, CONCAT(:link, t.id) AS task_link FROM planz_tasks t"
               " LEFT JOIN planz_users u ON u.id = t.assigned_to LEFT JOIN planz_milestones m ON m.id = t.milestone_id"
               f" LEFT JOIN planz_budgets b ON b.id = t.budget_id WHERE {where} ORDER BY {order} LIMIT {limit}")
        built = {"sql": sql, "params": p, "matched": matched,
                 "count_sql": f"SELECT COUNT(*) AS n FROM planz_tasks t WHERE {where}"}
        if split and spec.limit <= 0:
            built["split_sql"] = f"SELECT COUNT(*) AS tasks{LEAD_HELP} FROM planz_tasks t WHERE {where}"
        return built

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
        if spec.not_text.strip():
            conds.append(_left_out(spec.not_text, values["expenses"], "e.id", "x", p, matched))
        if (d := _date(spec.date_from)):
            p["dfrom"] = d
            conds.append("DATE(e.expense_date) >= :dfrom")
        if (d := _date(spec.date_to)):
            p["dto"] = d
            conds.append("DATE(e.expense_date) <= :dto")
        if spec.min_amount and spec.min_amount > 0:
            p["amin"] = spec.min_amount
            conds.append("e.amount > :amin")
        if spec.max_amount and spec.max_amount > 0:
            p["amax"] = spec.max_amount
            conds.append("e.amount < :amax")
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
        return {"sql": sql, "params": p, "matched": matched,
                "count_sql": f"SELECT COUNT(*) AS n, COALESCE(SUM(e.amount), 0) AS amount FROM planz_expenses e WHERE {where}"}

    if subject == "budgets":
        category = spec.category.strip()
        if spec.text.strip() and not category:
            # "speaker budget": the words name a category. No match is said (with the known names), not dropped.
            category = spec.text.strip()
        spent = "COALESCE((SELECT SUM(e.amount) FROM planz_expenses e WHERE e.budget_id = b.id AND e.project_id = :project_id), 0)"
        if spec.measure == "total" and not category:
            sql = ("SELECT (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id) AS total_budget,"
                   " (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses WHERE project_id = :project_id) AS total_spent,"
                   " (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id) -"
                   " (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses WHERE project_id = :project_id) AS remaining,"
                   f" {CURRENCY} AS currency")
            return {"sql": sql, "params": p, "matched": matched}
        conds = ["b.project_id = :project_id"]
        if category:
            conds.append("b.id " + _categories(category, values, resolve, p))
        if spec.over_budget:
            conds.append(f"{spent} > b.budget")
        if spec.unused:
            conds.append(f"{spent} = 0")
        order = {"smallest": "remaining ASC", "largest": "spent DESC"}.get(spec.order, "b.budget DESC")
        limit = f" LIMIT {min(spec.limit, MAX_ROWS)}" if spec.limit > 0 else ""
        # percent_spent: "which category is further over budget" has two answers, by amount and by share
        sql = (f"SELECT b.title AS category, b.budget, {spent} AS spent, b.budget - {spent} AS remaining,"
               f" ROUND(100.0 * {spent} / NULLIF(b.budget, 0), 1) AS percent_spent,"
               f" {CURRENCY} AS currency FROM planz_budgets b WHERE {' AND '.join(conds)} ORDER BY {order}{limit}")
        return {"sql": sql, "params": p, "matched": matched}

    if subject == "people":
        conds, part = [], ""
        on_project = ("(u.id IN (SELECT assigned_to FROM planz_tasks WHERE project_id = :project_id AND deleted = 0)"
                      " OR u.id IN ({ids}))").format(ids=", ".join(str(i) for i in values["people"]) or "0")
        conds.append(on_project)
        if spec.role.strip():
            conds.append("rp.role_id " + _roles(spec.role, values, resolve, p, matched))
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
               f" LEFT JOIN planz_roles_in_project rp ON rp.user_id = u.id{values.get('role_scope', '')}"
               " LEFT JOIN planz_roles r ON r.id = rp.role_id"
               f" WHERE {' AND '.join(conds)} ORDER BY u.first_name")
        if spec.measure == "count":
            sql = f"SELECT COUNT(*) AS people FROM ({sql}) x"
        return {"sql": sql, "params": p, "matched": matched}

    if subject == "milestones":
        conds = ["m.project_id = :project_id", "m.deleted = 0"]
        if spec.milestone.strip() or spec.text.strip():
            p["mid"] = resolve("milestone", spec.milestone.strip() or spec.text, values["milestones"])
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


def _add_related_expenses(rows: list, db, values: dict, project_id: int) -> None:
    """Give each of a few task rows the expenses whose titles match it ("May vest" -> 7,500,000).

    People ask what a task cost ("vest het bao nhieu", "mat them bn vu doi hoa"); the money is in expenses, under
    a title close to the task's. Only titles matching at least half the task's words count.
    """
    expenses = values.get("expenses") or {}
    found = {}
    for r in rows:
        # 0.6: "Dan do doi be trap" shares half its words with the rental "Thue ao dai doi be trap" and is unrelated
        ids, _, _ = match_titles(r["title"], expenses, min_share=0.6)
        found[r["title"]] = ids[:3]
    ids = sorted({i for v in found.values() for i in v})
    if not ids:
        return
    try:
        marks = ", ".join(f":x{i}" for i in range(len(ids)))
        got = {x["id"]: x for x in db._execute(
            f"SELECT id, title, amount FROM planz_expenses WHERE project_id = :project_id AND id IN ({marks})",
            parameters={"project_id": project_id, **{f"x{i}": v for i, v in enumerate(ids)}})}
    except Exception as e:  # the task answer stands without it
        logger.warning("Related expenses lookup failed: %s", e)
        return
    for r in rows:
        items = [got[i] for i in found[r["title"]] if i in got]
        if items:
            r["related_expenses"] = "; ".join(f"{x['title']}: {x['amount']}" for x in items)


def item_details(db, items: list, values: dict, *, project_id: int, workspace_link: str,
                 refs: list | None = None) -> list:
    """Full rows for a few items found by search (grounding.search_items), in the order given.

    items: objects with kind (task, deleted_task, expense, milestone, category) and id. Each row gets a
"kind"; tasks come with their description, link and related expenses, because the fact asked about one
    task is usually written there. A kind whose query fails is left out and logged; the others still answer.
    refs, if given, receives {kind, id} for each returned row, in the same order: the rows themselves carry
    no id (the model reads them), and an option the user picks must name its row exactly."""
    ids = {}
    for it in items:
        ids.setdefault("task" if it.kind == "deleted_task" else it.kind, []).append(int(it.id))
    spent = ("COALESCE((SELECT SUM(e.amount) FROM planz_expenses e WHERE e.budget_id = b.id"
             " AND e.project_id = :project_id), 0)")
    sql = {
        "task": ("SELECT t.id, t.title, t.deadline, " + STATUS_NAME + " AS status, t.status_changed_at AS done_at,"
                 " CONCAT(u.first_name, ' ', u.last_name) AS assignee, t.collaborators, m.title AS milestone,"
                 " b.title AS category, CASE t.priority_id WHEN 1 THEN 'low' WHEN 2 THEN 'medium' WHEN 3 THEN 'high'"
                 " END AS priority, t.description, CONCAT(:link, t.id) AS task_link FROM planz_tasks t"
                 " LEFT JOIN planz_users u ON u.id = t.assigned_to"
                 " LEFT JOIN planz_milestones m ON m.id = t.milestone_id"
                 " LEFT JOIN planz_budgets b ON b.id = t.budget_id WHERE t.project_id = :project_id AND t.id IN ({ids})"),
        "expense": (f"SELECT e.id, e.title, e.amount, e.expense_date, COALESCE(b.title, 'No category') AS category,"
                    f" {CURRENCY} AS currency FROM planz_expenses e LEFT JOIN planz_budgets b ON b.id = e.budget_id"
                    " WHERE e.project_id = :project_id AND e.id IN ({ids})"),
        "milestone": ("SELECT m.id, m.title, m.due_date, COUNT(t.id) AS tasks, COALESCE(SUM(t.status_id = 3), 0)"
                      f" AS done, COALESCE(SUM({LATE}), 0) AS late FROM planz_milestones m"
                      " LEFT JOIN planz_tasks t ON t.milestone_id = m.id AND t.deleted = 0"
                      " WHERE m.project_id = :project_id AND m.id IN ({ids}) GROUP BY m.id, m.title, m.due_date"),
        "category": (f"SELECT b.id, b.title, b.budget, {spent} AS spent, b.budget - {spent} AS remaining,"
                     f" {CURRENCY} AS currency FROM planz_budgets b"
                     " WHERE b.project_id = :project_id AND b.id IN ({ids})"),
    }
    got = {}
    for kind, wanted in ids.items():
        if kind not in sql:
            continue
        marks = ", ".join(f":i{n}" for n in range(len(wanted)))
        params = {"project_id": project_id, **{f"i{n}": v for n, v in enumerate(wanted)}}
        if kind == "task":
            params["link"] = workspace_link or ""
        try:
            for r in db._execute(sql[kind].replace("{ids}", marks), parameters=params):
                got[(kind, int(r["id"]))] = dict(r)
        except Exception as e:
            logger.error("Details of %s rows failed: %s: %s", kind, type(e).__name__, e)
    names = values.get("people") or {}
    out = []
    for it in items:
        kind = "task" if it.kind == "deleted_task" else it.kind
        r = got.get((kind, int(it.id)))
        if r is None:
            continue
        if refs is not None:
            refs.append({"kind": it.kind, "id": int(it.id)})
        r.pop("id", None)
        if kind == "task":
            who = [int(x) for x in str(r.get("collaborators") or "").split(",") if x.strip().isdigit()]
            r["collaborators"] = ", ".join(names.get(i, f"user {i}") for i in who) or None
        # title first, as in every other result: callers label a row by its first column
        out.append({**{k: v for k, v in r.items() if v is not None and v != ""}, "kind": kind})
    tasks = [r for r in out if r["kind"] == "task"]
    if tasks:
        _add_related_expenses(tasks, db, values, project_id)
    return out


def run(spec: QuerySpec, db, values: dict, *, project_id: int, user_id, workspace_link: str) -> dict:
    """Build and run. Returns {sql, params, rows, matched, note}; note is set (rows empty) for an unresolved name."""
    try:
        built = build(spec, values, project_id=project_id, user_id=user_id, workspace_link=workspace_link)
    except Unresolved as e:
        return {"sql": None, "params": {}, "rows": [], "matched": {}, "note": str(e), "open": e.open_name}
    rows = [dict(r) for r in db._execute(built["sql"], parameters=built["params"])]
    counted = _small_count(spec, rows)
    if counted:
        # The list form of the same spec: the answer can name the rows, and the count is their number.
        try:
            listed = build(spec.model_copy(update={"measure": "list"}), values, project_id=project_id,
                           user_id=user_id, workspace_link=workspace_link)
            named = [dict(r) for r in db._execute(listed["sql"], parameters=listed["params"])]
            if len(named) == counted:
                built, rows = listed, named
            else:
                logger.warning("Count of %s but the list form has %s rows; the count alone is answered", counted, len(named))
        except Exception as e:  # the count is still a right answer
            logger.warning("Could not list the rows behind a small count: %s: %s", type(e).__name__, e)
    behind = _total_behind_cap(db, built, spec, len(rows))
    if built.get("top") and len(rows) > built["top"]:
        last = rows[built["top"] - 1].get("tasks")
        rows = rows[:built["top"]] + [r for r in rows[built["top"]:] if r.get("tasks") == last]
    if spec.subject == "tasks" and 0 < len(rows) <= 5 and "title" in rows[0]:
        _add_related_expenses(rows, db, values, project_id)
    if spec.subject == "event" and len(rows) == 1:
        _add_milestone_dates(rows[0], db, project_id)
    split = _lead_help(db, built, rows)
    names = values["people"]
    for r in rows:
        # collaborators are stored as an id list; show names
        if "collaborators" in r:
            ids = [int(x) for x in str(r["collaborators"] or "").split(",") if x.strip().isdigit()]
            r["collaborators"] = ", ".join(names.get(i, f"user {i}") for i in ids) or None
        if "description" in r and len(rows) > 5:
            r.pop("description")  # long lists: titles are enough; one task: its notes may hold the answer
    return {**built, "rows": rows, "note": None, "total": behind.get("n"), "total_amount": behind.get("amount"),
            "split": split}


def _lead_help(db, built: dict, rows: list) -> dict | None:
    """{leads, helps}: of one person's tasks, how many they lead and how many they only help on. None when
    the spec is not one person's tasks in both parts, or the count failed (the rows still say the part)."""
    if built.get("split_sql"):
        try:
            row = dict(list(db._execute(built["split_sql"], parameters=built["params"]))[0])
        except Exception as e:
            logger.warning("Could not count led and helped tasks: %s: %s", type(e).__name__, e)
            return None
    elif rows and len(rows) == 1 and "leads" in rows[0]:
        row = rows[0]
    else:
        return None
    try:
        return {"leads": int(row.get("leads") or 0), "helps": int(row.get("helps") or 0)}
    except (TypeError, ValueError):
        return None


def _add_milestone_dates(row: dict, db, project_id: int) -> None:
    """The event row holds the project's start and deadline only; the day of the event is a milestone.

    Asked to confirm the party date, the answer read this row alone and said no date was recorded."""
    try:
        found = db._execute("SELECT title, due_date FROM planz_milestones WHERE project_id = :project_id "
                            f"AND deleted = 0 ORDER BY due_date LIMIT {SMALL_COUNT * 2}",
                            parameters={"project_id": project_id})
        dated = [f"{dict(m)['title']} ({str(dict(m)['due_date'])[:10]})" for m in found if dict(m).get("due_date")]
        if dated:
            row["milestones"] = "; ".join(dated)
    except Exception as e:  # the event row is still an answer to "what is this event"
        logger.warning("Could not add milestone dates to the event row: %s: %s", type(e).__name__, e)


def _small_count(spec: QuerySpec, rows: list) -> int:
    """The number counted when the spec is a plain count of tasks or expenses from 1 to SMALL_COUNT, else 0."""
    if spec.measure != "count" or spec.group_by or spec.subject not in ("tasks", "expenses") or len(rows) != 1:
        return 0
    try:
        n = int(rows[0].get("tasks" if spec.subject == "tasks" else "expenses") or 0)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n <= SMALL_COUNT else 0


def _total_behind_cap(db, built: dict, spec: QuerySpec, shown: int) -> dict:
    """{n, amount?} over every matching row when the list stopped at MAX_ROWS; {} when the list is whole.

    Asked for every unfinished task on an event with 127 of them, the answer said "there are 50": the writer
    only sees the rows it is given. A limit the user asked for ("top 3") is not a cut."""
    if not built.get("count_sql") or spec.limit > 0 or shown < MAX_ROWS:
        return {}
    try:
        row = dict(list(db._execute(built["count_sql"], parameters=built["params"]))[0])
    except Exception as e:  # the list is still right as far as it goes; only the total is unknown
        logger.warning("Could not count the rows behind the %s-row cap: %s: %s", MAX_ROWS, type(e).__name__, e)
        return {}
    return row if int(row.get("n") or 0) > shown else {}


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def figure(spec: QuerySpec, result: dict) -> dict | None:
    """The one number or date a result stands for, as {what, value} or {what, date}; None when it is a
    table (a grouping) or a subject with no single figure. Used when an answer needs two results set against
    each other: code does the arithmetic, the answer writer copies it."""
    rows = result.get("rows") or []
    if spec.group_by or result.get("note"):
        return None
    first = rows[0] if rows else {}
    if spec.subject == "tasks":
        if len(rows) == 1 and "tasks" in first:
            return {"what": "tasks", "value": int(_number(first["tasks"]) or 0)}
        if spec.measure == "list" and len(rows) == 1 and first.get("deadline"):
            return {"what": f"deadline of '{first.get('title')}'", "date": first["deadline"]}
        # a list, or a small count that run() turned into its rows
        return {"what": "tasks", "value": int(result.get("total") or len(rows))}
    if spec.subject == "expenses":
        if len(rows) == 1 and "total" in first and "title" not in first:
            key = "expenses" if spec.measure == "count" else "total"
            return {"what": "expenses" if key == "expenses" else "amount spent", "value": _number(first[key]) or 0}
        if spec.measure == "count":
            return {"what": "expenses", "value": int(result.get("total") or len(rows))}
        amount = result.get("total_amount")
        return {"what": "amount spent",
                "value": _number(amount) if amount is not None else sum(_number(r.get("amount")) or 0 for r in rows)}
    if spec.subject == "budgets":
        if len(rows) == 1 and "total_budget" in first:
            return {"what": "planned budget of the whole event", "value": _number(first["total_budget"]) or 0}
        if rows:
            return {"what": "planned budget", "value": sum(_number(r.get("budget")) or 0 for r in rows)}
        return None
    if spec.subject == "milestones" and len(rows) == 1 and first.get("due_date"):
        return {"what": f"date of milestone '{first.get('title')}'", "date": first["due_date"]}
    return None


def _as_date(value) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def combine(first: dict, second: dict) -> dict | None:
    """The arithmetic between two figures: difference, share and sum for two numbers, days for two dates.
    None when one is a number and the other a date (nothing to compute; text-to-SQL answers instead)."""
    out = {"first": first, "second": second}
    if "value" in first and "value" in second:
        a, b = first["value"], second["value"]

        def tidy(x):
            return int(x) if float(x) == int(x) else round(x, 2)
        out["first"], out["second"] = {**first, "value": tidy(a)}, {**second, "value": tidy(b)}
        out["first_minus_second"] = tidy(a - b)
        if first["what"] == second["what"]:
            out["first_plus_second"] = tidy(a + b)
        if b:
            out["first_as_percent_of_second"] = round(100 * a / b, 1)
        if a:
            # both directions: which figure the model put first is not fixed ("spent out of budget")
            out["second_as_percent_of_first"] = round(100 * b / a, 1)
        return out
    if "date" in first and "date" in second:
        da, db_ = _as_date(first["date"]), _as_date(second["date"])
        if da is None or db_ is None:
            return None
        out["first"], out["second"] = {**first, "date": da.isoformat()}, {**second, "date": db_.isoformat()}
        out["days_from_first_to_second"] = (db_ - da).days
        return out
    return None


# Filters each subject's query reads. One set on a subject that does not read it used to vanish without a word:
# "speaker budget" with subject budgets and text "speaker" returned the whole event's totals. The event subject
# is left out: it is one row whatever the filters say.
FILTERS_READ = {
    "tasks": {"person", "also_person", "role", "status", "milestone", "category", "priority", "missing", "text",
              "not_text", "date_from", "date_to"},
    "expenses": {"category", "missing", "text", "not_text", "date_from", "date_to", "min_amount", "max_amount"},
    "budgets": {"category", "text", "over_budget", "unused"},
    "people": {"role", "text"},
    "milestones": {"milestone", "text", "date_from", "date_to"},
}
_FILTER_FIELDS = ("person", "also_person", "not_text", "status", "milestone", "category", "priority", "role", "text", "date_from", "date_to",
                  "missing", "over_budget", "unused", "min_amount", "max_amount")


def ignored_filters(spec: QuerySpec) -> dict:
    """{field: value} of filters the spec sets that its subject's query does not read."""
    read = FILTERS_READ.get(spec.subject)
    if read is None:
        return {}
    set_fields = spec.model_dump(exclude_defaults=True)
    out = {f: set_fields[f] for f in _FILTER_FIELDS if f in set_fields and set_fields[f] and f not in read}
    if spec.subject == "budgets" and spec.measure == "total" and not (spec.category.strip() or spec.text.strip()):
        # the event-wide total is one row: "over budget" / "unused" pick categories, so they need the list
        out.update({f: True for f in ("over_budget", "unused") if getattr(spec, f)})
    return out
