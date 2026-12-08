"""Fixed queries for the questions people ask most, tried before text-to-SQL.

The model only picks a tool and fills a few fields (status, person, category, milestone); code matches
names against this project's data, binds every value as a parameter and runs SQL written here. A
question no tool fits goes to text-to-SQL as before. The SQL gold set (tests/sql_gold.json) names the
tool for each question, so every tool is tested on the fake PlanZ database.

Assumptions about the PlanZ schema, taken from the few-shot examples: status_id 1 to do, 2 in progress,
3 done; budget_id 0 and assigned_to 0 mean none; late means not done and past the deadline, or done after
it. planz_milestones.title is assumed (the examples only use SELECT *).
"""
import logging
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from utils.vn_parsing import normalize_text

from .sql_guard import role_scope
from .value_hints import closest

logger = logging.getLogger(__name__)

MAX_ROWS = 50
TOOL_NAMES = ("budget_summary", "budget_by_category", "over_budget", "expenses", "task_counts", "list_tasks",
              "milestones", "event_info", "members", "none")

CURRENCY = ("COALESCE((SELECT currency_symbol FROM planz_currency WHERE project_id = :project_id LIMIT 1), "
            "(SELECT setting_value FROM planz_settings WHERE setting_name = 'currency_symbol')) AS currency")
LATE = ("(t.deadline <= NOW() AND (t.status_id IN (1, 2) OR "
        "(t.status_id = 3 AND t.status_changed_at > t.deadline)))")
STATUS = {"todo": "t.status_id = 1", "in_progress": "t.status_id = 2", "done": "t.status_id = 3", "late": LATE,
          "open": "t.status_id IN (1, 2)"}
WITHOUT = {"budget": "t.budget_id = 0", "deadline": "t.deadline IS NULL", "assignee": "t.assigned_to = 0"}
BY_CATEGORY = ("SELECT b.title AS category, b.budget, COALESCE(SUM(e.amount), 0) AS spent, " + CURRENCY +
               " FROM planz_budgets b LEFT JOIN planz_expenses e ON e.budget_id = b.id"
               " WHERE b.project_id = :project_id{where} GROUP BY b.id, b.title, b.budget{having}"
               " ORDER BY b.budget DESC")

TOOL_PROMPT = """Pick the fixed query that answers the question about this event, and fill its fields.
Use 'none' if no tool fits; another system will write SQL for it.

Tools:
- budget_summary: total budget, total spent and what is left.
- budget_by_category: budget and spending per category; set category for one category (e.g. catering).
- over_budget: categories where spending is above their budget.
- expenses: individual expenses; order largest or recent; limit for "top N"/"biggest" (1 for the biggest);
  category to keep one category.
- task_counts: how many tasks in total and per status; group_by 'person' for the count per person.
- list_tasks: tasks, with status (any, todo, in_progress, done, late, open = not done yet), person ('me' for the user asking, a
  name as written, or empty for everyone) and without (budget, deadline, assignee) for tasks missing one.
- milestones: milestones with their task counts and done counts; milestone to keep one; position first,
  last or next for one milestone by due date.
- event_info: the event's name, description, start date and deadline.
- members: who works on the event, with their roles; role to keep one role (e.g. planner); task for the
  people on one task (its assignee and collaborators).

Copy names as the user wrote them; do not guess full names. Fill only the fields the chosen tool lists;
leave the others null. If the question needs anything the tool cannot do (a date range, a sum of several
categories, a milestone filter on tasks, the first or last task or expense), write it in unsupported, or
pick none.

Vietnamese: khoan chi = expense, hang muc = category, ngan sach = budget, cot moc = milestone,
cong viec / viec = task, tre / qua han = late, xong / hoan thanh = done, dang lam = in_progress,
can lam / chua bat dau = todo, chua xong = open. 'toi' and 'minh' (with its accent) mean the user asking;
Minh without an accent is a person's name.
"""


# For the local decision model (modules/services/decision.py): the question it answers and one line per
# tool, taken from TOOL_PROMPT so the two never drift apart.
DECIDE_QUESTION = ("Which fixed query answers this question about the user's event? Vietnamese words: khoan chi = "
                   "expense, hang muc = category, ngan sach = budget, cot moc = milestone, cong viec / viec = task, "
                   "tre / qua han = late, xong / hoan thanh = done, chua xong = open.")
NONE_OPTION = ("none", "No fixed query fits (a date range, a sum of several categories, a count per person, a role, "
                       "a milestone filter on tasks, the first or last of something); SQL will be written.")


def tool_options() -> list:
    """[(tool, description)] for every tool in TOOL_PROMPT, then 'none'."""
    desc, last = {}, None
    for line in TOOL_PROMPT.split("Tools:")[1].split("Copy names")[0].strip().splitlines():
        line = line.strip()
        if line.startswith("- "):
            last, _, d = line[2:].partition(":")
            desc[last] = d.strip()
        elif line and last:
            desc[last] += " " + line
    missing = set(TOOL_NAMES) - set(desc) - {"none"}
    if missing:
        raise ValueError(f"TOOL_PROMPT has no line for {sorted(missing)}")
    return list(desc.items()) + [NONE_OPTION]


class ToolChoice(BaseModel):
    # Every field but tool is nullable: a JSON schema makes the model write every key, and without a null
    # option small models fill them with noise (order 'recent', limit 1) on almost every call.
    tool: Literal[TOOL_NAMES] = Field(description="The tool that answers the question, or none.")
    status: Literal["any", "todo", "in_progress", "done", "late", "open"] | None = "any"
    person: str | None = Field("", description="'me', a name as the user wrote it, or null for everyone.")
    without: Literal["", "budget", "deadline", "assignee"] | None = ""
    category: str | None = Field("", description="Budget category as the user wrote it, or null.")
    milestone: str | None = Field("", description="Milestone name as the user wrote it, or null.")
    role: str | None = Field("", description="Role as the user wrote it (members), or null.")
    task: str | None = Field("", description="Task title as the user wrote it (members), or null.")
    group_by: Literal["", "person"] | None = ""
    position: Literal["", "first", "last", "next"] | None = ""
    order: Literal["largest", "recent"] | None = "largest"
    limit: int | None = Field(0, description="How many rows the user asked for; null when they did not say.")
    unsupported: str | None = Field("", description="What the question needs that the tool cannot do, or null.")

    @model_validator(mode="after")
    def _nulls_to_defaults(self):
        for name, field in type(self).model_fields.items():
            if getattr(self, name) is None:
                object.__setattr__(self, name, field.default)
        return self


# Words that must appear in the question before a field counts as asked for (diacritics removed).
SELF_WORDS = ("my", "me", "i", "mine", "myself", "toi", "minh", "tui")
# What the model may write for the user asking. Plain 'minh' is left out on purpose: it is also a common
# name (Minh), so only the accented 'm\u00ecnh' means 'me'.
SELF_VALUES = ("me", "my", "i", "t\u00f4i", "toi", "tui", "m\u00ecnh")


def _is_self(person: str) -> bool:
    return person.strip().lower() in SELF_VALUES
NEGATION_WORDS = ("no", "not", "without", "missing", "unassigned", "none", "nobody", "khong", "chua", "thieu")


# Phrases (diacritics removed) that a status or a 'without' needs in the question.
STATUS_WORDS = {
    "late": ("late", "overdue", "behind", "past due", "tre", "qua han", "cham"),
    "done": ("done", "finished", "completed", "complete", "xong", "hoan thanh"),
    "in_progress": ("in progress", "ongoing", "doing", "dang lam", "dang thuc hien", "dang tien hanh"),
    "todo": ("to do", "todo", "not started", "chua bat dau", "can lam"),
    "open": ("not done", "open", "unfinished", "remaining", "pending", "still", "chua xong", "chua hoan thanh"),
}
OPEN_PHRASES = ("not done", "not finished", "not completed", "chua xong", "chua hoan thanh")
WITHOUT_WORDS = {
    "budget": ("budget", "ngan sach"),
    "deadline": ("deadline", "due date", "han chot", "thoi han", "han"),
    "assignee": ("assign", "assigned", "assignee", "owner", "nobody", "giao", "phu trach"),
}


def _says(text: str, phrases, status: str = "") -> bool:
    """text is normalized words joined by spaces. 'chua xong' (not done) does not count as 'done'."""
    if status == "done":
        for phrase in OPEN_PHRASES:
            text = re.sub(rf"\b{phrase}\b", " ", text)
    return any(re.search(rf"\b{re.escape(p)}\b", text) for p in phrases)


def _words(text: str) -> set:
    return set(re.findall(r"[a-z0-9]+", normalize_text(text)))


# Questions that narrow a whole list in a way no fixed query can: a count per person, or the first/last
# item. The model often picks the closest tool anyway and answers with every row; text-to-SQL does better.
# Per person only: task_counts already splits by status ("tasks per status" must stay a fixed query).
PER_GROUP_PHRASES = ("each person", "per person", "every person", "each member", "per member", "each of them",
                     "by person", "by assignee", "per assignee", "moi nguoi", "tung nguoi", "moi thanh vien",
                     "tung thanh vien", "theo nguoi", "theo tung nguoi")
ORDER_PHRASES = ("first", "last", "earliest", "latest", "next", "soonest", "dau tien", "cuoi cung", "den truoc",
                 "som nhat", "muon nhat", "tiep theo", "sap toi", "gan nhat")
SCOPE_LIMITS = {"task_counts": PER_GROUP_PHRASES, "members": PER_GROUP_PHRASES + ORDER_PHRASES,
                "milestones": ORDER_PHRASES, "list_tasks": ORDER_PHRASES}


def out_of_scope(choice: ToolChoice, question: str) -> str | None:
    """Why the chosen tool cannot answer this question (it asks per person, or for the first or last), or None."""
    text = " ".join(re.findall(r"[a-z0-9]+", normalize_text(question)))
    limits = SCOPE_LIMITS.get(choice.tool, ())
    if choice.group_by == "person":
        limits = tuple(p for p in limits if p not in PER_GROUP_PHRASES)
    if choice.position:
        limits = tuple(p for p in limits if p not in ORDER_PHRASES)
    hit = next((p for p in limits if re.search(rf"\b{p}\b", text)), None)
    return f"'{hit}' asks for something {choice.tool} cannot do" if hit else None


def ground(choice: ToolChoice, question: str) -> tuple:
    """Clears fields the question never mentions. Small models fill fields from the prompt's examples (a
    'without budget' or 'me' nobody asked for), which silently filters the rows. Returns (choice, dropped)."""
    words, text = _words(question), " ".join(re.findall(r"[a-z0-9]+", normalize_text(question)))
    fields = choice.model_fields
    dropped = []
    for field in ("person", "category", "milestone", "role", "task"):
        value = getattr(choice, field).strip()
        if not value:
            continue
        if field == "person" and _is_self(value):
            asked = bool(words & set(SELF_WORDS))
        else:
            phrase = " ".join(re.findall(r"[a-z0-9]+", normalize_text(value)))
            # an optional plural s: the question says "planners", the role is "planner"
            asked = bool(phrase) and re.search(rf"\b{re.escape(phrase)}s?\b", text) is not None
        if not asked:
            dropped.append(field)
    if choice.status not in ("any", None) and not _says(text, STATUS_WORDS[choice.status], choice.status):
        dropped.append("status")
    # 'co ... khong?' is how Vietnamese asks yes/no, so a final 'khong' is not a negation
    negations = set(text.split()[:-1]) if text.endswith(" khong") else words
    if choice.without and not (negations & set(NEGATION_WORDS) and _says(text, WITHOUT_WORDS[choice.without])):
        dropped.append("without")
    if choice.group_by and not _says(text, PER_GROUP_PHRASES):
        dropped.append("group_by")
    if choice.position and not _says(text, ORDER_PHRASES):
        dropped.append("position")
    if dropped:
        choice = choice.model_copy(update={f: fields[f].default for f in dropped})
    return choice, dropped


# Fields each tool can use. A filled field outside this set means the question asks for more than the tool
# does (a milestone filter on list_tasks, a person on task_counts), so text-to-SQL should answer it instead.
TOOL_FIELDS = {
    "budget_summary": (), "task_counts": ("group_by",), "event_info": (), "members": ("role", "task"),
    "budget_by_category": ("category",), "over_budget": ("category",),
    "expenses": ("category", "order", "limit"),
    "list_tasks": ("status", "person", "without"),
    "milestones": ("milestone", "position"),
}


# Only names count: ground() has already checked that the question mentions them. Small models fill the enum
# fields (status, order, limit) with noise on most calls, and in Vietnamese 'minh'/'toi' are ordinary subjects
# ("we spent") and 'khong' ends most yes/no questions, so 'me' and 'without' are weak signals too.
SIGNAL_FIELDS = ("person", "category", "milestone", "role", "task", "group_by", "position")
# Models often write 'none' instead of null when nothing is missing.
PLACEHOLDERS = ("", "none", "null", "n/a", "na", "nothing", "no")


def unused_fields(choice: ToolChoice) -> list:
    """Grounded fields the chosen tool cannot use: the question asks for more than this tool does."""
    allowed = TOOL_FIELDS.get(choice.tool, ())
    if re.sub(r"[^a-z/]", "", choice.unsupported.lower()) not in PLACEHOLDERS:
        return ["unsupported"]
    return [name for name in SIGNAL_FIELDS
            if name not in allowed and getattr(choice, name) != ToolChoice.model_fields[name].default
            and not (name == "person" and _is_self(choice.person))]


def _match(text: str, options: dict) -> tuple:
    """(id, label) of the option best matching text, or (None, None). options: label -> id."""
    lowered = {label.lower(): label for label in options}
    if text.strip().lower() in lowered:
        label = lowered[text.strip().lower()]
        return options[label], label
    found = closest(text, list(options), limit=1)
    return (options[found[0]], found[0]) if found else (None, None)


def _people(db, project_id: int) -> dict:
    rows = db._execute("SELECT DISTINCT u.id, u.first_name, u.last_name FROM planz_users u WHERE u.id IN "
                       "(SELECT assigned_to FROM planz_tasks WHERE project_id = :project_id AND deleted = 0)",
                       parameters={"project_id": project_id})
    return {" ".join(p for p in (r["first_name"], r["last_name"]) if p): r["id"] for r in rows}


def _titles(db, table: str, project_id: int) -> dict:
    # table comes from this module, never from the model
    rows = db._execute(f"SELECT id, title FROM {table} WHERE project_id = :project_id",
                       parameters={"project_id": project_id})
    return {r["title"]: r["id"] for r in rows if r["title"]}


def _roles(db, project_id: int) -> dict:
    """Roles held by people on this project's tasks (and of this project, when the table says so). The whole
    planz_roles table would put every project's role names in the prompt."""
    rows = db._execute("SELECT DISTINCT r.id, r.title FROM planz_roles r JOIN planz_roles_in_project rp "
                       "ON rp.role_id = r.id WHERE rp.user_id IN (SELECT assigned_to FROM planz_tasks "
                       f"WHERE project_id = :project_id AND deleted = 0){role_scope(db, 'rp', 'project_id')}",
                       parameters={"project_id": project_id})
    return {r["title"]: r["id"] for r in rows if r["title"]}


def _tasks(db, project_id: int) -> dict:
    rows = db._execute("SELECT id, title FROM planz_tasks WHERE project_id = :project_id AND deleted = 0",
                       parameters={"project_id": project_id})
    return {r["title"]: r["id"] for r in rows if r["title"]}


def _not_found(kind: str, text: str, options: dict) -> str:
    known = ", ".join(sorted(options)) or "none"
    return f"No {kind} in this event matches '{text}'. Known {kind}s: {known}."


def run_tool(choice: ToolChoice, db, *, project_id: int, user_id, workspace_link: str) -> dict:
    """Returns {tool, sql, params, rows, matched, note}. note explains an empty answer (unknown name, no user)."""
    if choice.tool == "none":
        raise ValueError("'none' is not a tool; use text-to-SQL")
    params = {"project_id": project_id}
    matched, note, sql = {}, None, None

    def lookup(kind, text, options):
        nonlocal note
        found_id, label = _match(text, options)
        if found_id is None:
            note = _not_found(kind, text, options)
        else:
            matched[kind] = label
        return found_id

    tool = choice.tool
    if tool == "budget_summary":
        sql = ("SELECT (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id) AS total_budget,"
               " (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses WHERE project_id = :project_id) AS total_spent,"
               " (SELECT COALESCE(SUM(budget), 0) FROM planz_budgets WHERE project_id = :project_id) -"
               " (SELECT COALESCE(SUM(amount), 0) FROM planz_expenses WHERE project_id = :project_id) AS remaining, "
               + CURRENCY)
    elif tool in ("budget_by_category", "over_budget"):
        where = ""
        if choice.category.strip():
            params["budget_id"] = lookup("category", choice.category, _titles(db, "planz_budgets", project_id))
            where = " AND b.id = :budget_id"
        having = " HAVING COALESCE(SUM(e.amount), 0) > b.budget" if tool == "over_budget" else ""
        sql = BY_CATEGORY.format(where=where, having=having)
    elif tool == "expenses":
        where = ""
        if choice.category.strip():
            params["budget_id"] = lookup("category", choice.category, _titles(db, "planz_budgets", project_id))
            where = " AND e.budget_id = :budget_id"
        order = "e.amount DESC" if choice.order == "largest" else "e.expense_date DESC"
        params["limit"] = min(choice.limit, MAX_ROWS) if choice.limit > 0 else MAX_ROWS
        sql = ("SELECT e.title, e.amount, e.expense_date, b.title AS category, " + CURRENCY +
               " FROM planz_expenses e LEFT JOIN planz_budgets b ON e.budget_id = b.id"
               f" WHERE e.project_id = :project_id{where} ORDER BY {order} LIMIT :limit")
    elif tool == "task_counts":
        counts = ("COUNT(*) AS total_tasks, SUM(t.status_id = 1) AS todo, SUM(t.status_id = 2) AS in_progress,"
                  f" SUM(t.status_id = 3) AS done, SUM({LATE}) AS late")
        if choice.group_by == "person":
            # By assignee; a task with nobody assigned (assigned_to 0) gets its own row.
            sql = (f"SELECT COALESCE(u.first_name, 'Unassigned') AS first_name, u.last_name, {counts}"
                   " FROM planz_tasks t LEFT JOIN planz_users u ON u.id = t.assigned_to"
                   " WHERE t.project_id = :project_id AND t.deleted = 0"
                   " GROUP BY t.assigned_to, u.first_name, u.last_name ORDER BY total_tasks DESC")
        else:
            sql = f"SELECT {counts} FROM planz_tasks t WHERE t.project_id = :project_id AND t.deleted = 0"
    elif tool == "list_tasks":
        conds = ["t.project_id = :project_id", "t.deleted = 0"]
        if choice.status != "any":
            conds.append(STATUS[choice.status])
        if choice.without:
            conds.append(WITHOUT[choice.without])
        person = choice.person.strip()
        if _is_self(person):
            if user_id is None:
                note = "The user asking is not known, so 'my tasks' cannot be answered."
            params["person_id"] = user_id
            matched["person"] = "the user asking"
        elif person:
            params["person_id"] = lookup("person", person, _people(db, project_id))
        if "person_id" in params:
            params["person_text"] = str(params["person_id"])
            conds.append("(t.assigned_to = :person_id OR FIND_IN_SET(:person_text, t.collaborators))")
        params["workspace_link"] = workspace_link or ""
        sql = ("SELECT t.title, t.deadline, CASE t.status_id WHEN 1 THEN 'to do' WHEN 2 THEN 'in progress'"
               " WHEN 3 THEN 'done' ELSE 'other' END AS status, CONCAT(:workspace_link, t.id) AS task_link"
               f" FROM planz_tasks t WHERE {' AND '.join(conds)} ORDER BY t.deadline ASC LIMIT {MAX_ROWS}")
    elif tool == "milestones":
        where = ""
        if choice.milestone.strip():
            params["milestone_id"] = lookup("milestone", choice.milestone, _titles(db, "planz_milestones", project_id))
            where = " AND m.id = :milestone_id"
        # first/last by due date; next is the first one not yet due (today counts).
        order, limit = {"first": ("ASC", " LIMIT 1"), "last": ("DESC", " LIMIT 1"),
                        "next": ("ASC", " LIMIT 1")}.get(choice.position, ("ASC", ""))
        if choice.position == "next":
            where += " AND m.due_date >= DATE(NOW())"
        sql = ("SELECT m.title, m.due_date, COUNT(t.id) AS total_tasks, COALESCE(SUM(t.status_id = 3), 0) AS done_tasks"
               " FROM planz_milestones m LEFT JOIN planz_tasks t ON t.milestone_id = m.id AND t.deleted = 0"
               f" WHERE m.project_id = :project_id AND m.deleted = 0{where}"
               f" GROUP BY m.id, m.title, m.due_date ORDER BY m.due_date {order}{limit}")
    elif tool == "event_info":
        sql = "SELECT title, description, start_date, deadline FROM planz_projects WHERE id = :project_id"
    elif tool == "members":
        base = ("SELECT u.first_name, u.last_name, COALESCE(r.title, 'No Role Assigned') AS role{part} FROM planz_users u"
                f" LEFT JOIN planz_roles_in_project rp ON rp.user_id = u.id{role_scope(db, 'rp', 'project_id')}"
                " LEFT JOIN planz_roles r ON r.id = rp.role_id"
                " WHERE {who}{where} ORDER BY u.first_name")
        who = "u.id IN (SELECT assigned_to FROM planz_tasks WHERE project_id = :project_id AND deleted = 0)"
        part, where = "", ""
        if choice.role.strip():
            params["role_id"] = lookup("role", choice.role, _roles(db, project_id))
            where += " AND rp.role_id = :role_id"
        if choice.task.strip():
            params["task_id"] = lookup("task", choice.task, _tasks(db, project_id))
            # The assignee and every collaborator (a comma-separated id list) of that one task.
            who = ("u.id IN (SELECT assigned_to FROM planz_tasks WHERE id = :task_id AND project_id = :project_id) OR FIND_IN_SET(u.id,"
                   " (SELECT collaborators FROM planz_tasks WHERE id = :task_id AND project_id = :project_id))")
            who = f"({who})"
            part = (", CASE WHEN u.id = (SELECT assigned_to FROM planz_tasks WHERE id = :task_id AND project_id = :project_id)"
                    " THEN 'assignee' ELSE 'collaborator' END AS part")
        sql = base.format(part=part, who=who, where=where)
    else:
        raise ValueError(f"unknown tool {tool!r}")

    if note:  # an unknown name: say so instead of running a query that cannot match
        logger.info("Tool %s not run: %s", tool, note)
        return {"tool": tool, "sql": sql, "params": params, "rows": [], "matched": matched, "note": note}
    rows = db._execute(sql, parameters=params)
    return {"tool": tool, "sql": sql, "params": params, "rows": list(rows), "matched": matched, "note": None}
