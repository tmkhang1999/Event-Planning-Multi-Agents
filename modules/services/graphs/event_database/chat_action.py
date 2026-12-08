"""One action step per chat turn: decide what to do, with the conversation's structured state in view.

Replaces three separate model calls of the older flow (rewrite the follow-up, classify, pick a query). On
realistic chat logs those hand-offs lost most answers: the rewrite dropped the filters of the previous turn,
the classifier sent a seventh of data questions to small talk, and the query step never saw the history.
Here one call sees the raw message, the last turns, the previous spec and the items it showed, and returns:
  query   - a QuerySpec for the query builder (often the previous spec with one field changed)
  sql     - the builder cannot express it; text-to-SQL answers the stand-alone question
  clarify - a short question back (two people with that name, no way to tell what "it" is)
  reply   - small talk, thanks, or out of scope (changing data, writing help, advice); no data is invented
After a query runs, one more call may revise the spec when the result looks wrong (see observation()).
"""
import json
import re
from typing import Literal

from pydantic import BaseModel, Field

from utils.vn_parsing import normalize_text

from .query_builder import SELF_VALUES, QuerySpec

# Whose rows. The action step sets person 'me' too often ("check ho c" = a favour asked) and, asked for its
# evidence inside the same 27-field answer, leaves the evidence empty; asked again to "quote or remove", it
# removes filters the user did ask for. So a "me" filter is settled by ONE small question of its own
# (WHOSE_PROMPT), neutral and with nothing else to decide. On two events that kept 34 of 35 filters the user
# asked for and none they did not; cue patterns kept 27 and added 6, the quote check kept 25 and added 2.
WHOSE_PROMPT = """A user of an event-planning app sent a message. Decide whose tasks or rows the message asks about.

- own: the message itself says the user asks about their OWN tasks or rows (what they must do, what is assigned to them, what they help with, tasks they are or are not responsible for).
- continues_previous: the message names no owner and only narrows or continues the previous question ("only the overdue ones", "and next week?").
- not_own: it asks about the whole event, a team, another person or one item; or the pronoun only addresses the assistant or asks a favour ("check for me", "show me", "giup em", "ho c", "cho a xem", a final "e"/"a" particle); or "nha minh" / "our" meaning the family or the whole event.

Vietnamese users call themselves em, minh, toi, tui, anh (a), chi (c), and address the assistant the same way.

When the answer is own, also say which part the user plays on those tasks:
- any (the default): "my tasks", "what do I have to do", "what am I on", "tasks with my name", "ben minh", "viec cua em". It covers the tasks they lead and the tasks they help on.
- assignee: only when the message says they lead it: "I am responsible for", "assigned to me", "giao cho minh", "em phu trach", "minh chiu trach nhiem".
- collaborator: only when it says they help: "tasks I help on", "I support", "em ho tro", "em lam cung", "can em phu".
When the message sets one part aside to ask for the other ("besides what I lead, what do I help on"), give the part it asks FOR. When it asks for both ("my late tasks, the ones I help on too", "ca viec ho tro nua"), the part is any.
- not_assignee: tasks that are not theirs to lead ("which tasks are not mine").

The user asking: {user}
Previous message of the user: {previous}
Message: {message}"""


class WhoseRows(BaseModel):
    words: str = Field(description="The words of the message that decide it, copied as written; empty if none.")
    scope: Literal["own", "continues_previous", "not_own"]
    # The spec's own person_part was "assignee" for a plain "what am I on" too often; this answer replaces it.
    part: Literal["any", "assignee", "collaborator", "not_assignee"] | None = "any"


def keeps_self(scope: str | None, previous_asked_self: bool) -> str:
    """What becomes of a "me" filter after the small question: "own" (the message asks for the asker's rows),
    "continued" (it continues a turn that did), "unchecked" (the question could not be asked: the model's
    filter stands) or "dropped"."""
    if scope is None:
        return "unchecked"
    if scope == "own":
        return "own"
    return "continued" if scope == "continues_previous" and previous_asked_self else "dropped"


ACTION_PROMPT = """You are the assistant inside an event-planning app. The user chats about ONE event and you can
read its tasks, people, budgets, expenses and milestones (read only: you cannot change anything).

For each message choose one action:
- lookup: the message is about ONE thing in this event (a task, a payment, a milestone, a budget category):
  one of its fields (deadline, status, who does it or helps, whether it still exists), a fact written in its
  notes (a time, a quantity, a place, a name, who provides what, what was changed), or a yes/no about it
  ("has the cake been ordered?"). Put in find the thing asked about in a few words, with what earlier turns
  say it is ("it", "that one", "cai nay" = the item the previous answer showed). Code searches titles and
  notes by words and by meaning, and the answer is read from the items found: you need no exact title and
  no spec.
- query: the message asks for the rows that fit filters (a person, a status, dates, a category, a milestone,
  an amount), for a count, a sum or a ranking, or for facts of the event itself. Fill spec.
  When the answer needs TWO figures set against each other (this month against last month, what was spent
  against the budget, done out of all as a percentage, two counts side by side, one set added to another,
  the days between two deadlines), it is still query: fill spec with the first and spec2 with the second,
  each a full spec of its own (a period, a status or a category differs between them). Code runs both and
  computes the difference, the percentage, the sum and the days between; you compute nothing.
- sql: it asks for this event's data but neither one spec nor two can express it (three or more figures,
  arithmetic across several categories, a what-if, a condition between two columns). Another system writes
  SQL. When only a PART of the request is beyond the spec, still fill spec with what applies and write the
  missing part in spec.unsupported: code sends it to SQL with those filters.
- clarify: you cannot tell what the user means even with the conversation (e.g. a first name two people
  share, "it" with nothing earlier to refer to). Put a short question in reply. Also clarify when the message
  names no item and nothing earlier does ("has it been paid?", "why are some not done?" as a first message),
  or when a word fits two different things in this event's data ("extra costs": overspending or the
  expenses titled as extras; "money left" for a part of the event that has no budget of its own). Do not
  clarify what one reading of the data answers plainly, nor which role a team means: a team that spans
  several roles is all of them (spec.role "A | B").
- overview: the message asks how the event as a whole is going, for a summary or a status report, what
  needs attention, what is at risk, whether it is on track, or what to do next ("tinh hinh chung sao roi",
  "co gi can lo khong", "co kip khong", "nen uu tien gi truoc", "give me a status update"). Code computes the event's figures and the points that
  need attention, and the answer or advice is written from them: you need no spec. A question about one
  number ("how many tasks are overdue", "% done") is query, not overview. The same question about a PART of
  the event ("what should I do first this week", "anything at risk before the rehearsal", "who should I
  chase in the catering team", "anything there to pull forward") is overview too: also fill spec with
  subject tasks and the filters of that part (person, me, milestone, category, dates; continue the
  previous spec when it is about the items shown before). Leave spec null for the whole event.
- reply: greetings, thanks, complaints, or anything that is not a question about this event's data. Set
  reply_kind: not_stored when it asks for something the app does not store (see "Not stored" below),
  decline_write when it asks you to change data or to act (see "It cannot" below), chat for the rest
  (small talk, writing help, general advice not about this event). For not_stored and decline_write put
  the thing asked for in about, in the user's words; code writes the reply. For chat put a short, polite
  answer in reply. Never invent data.

One thing or many: "when is the cake tasting due", "who helps with the seating plan", "is the fireworks task
still there", "dat in bao nhieu thiep" (a quantity written in a task, even right after a money question) are
lookup. A fact asked without naming its task ("what time does the band arrive") is lookup too: find = "band
arrival time". "which tasks are overdue", "my tasks this week", "how many tasks are done" are query. Facts
about the event itself (venue, guest count, dates) are query with subject event.

Money: "how much did X cost", "how much extra", "paid how much" about a thing bought or a change is a
question about expenses (subject expenses, text = words of X), not about the task with that name.

Whose rows: set person 'me' only when words of this message say the user asks about their OWN tasks or rows
("viec cua em", "minh con viec gi", "my tasks", "am I on"), and copy those words into person_words; or when
the previous spec has person 'me' and this message continues that question. A pronoun that addresses you or
asks a favour ("ho c", "giup em", "dum a", "cho a xem" = show me, "check for me") is not such words, and
neither is "em/minh" in a question about one item's facts.

Set only the filters the message or the previous spec states. Do not add person, status or dates on your own.

Dates: a day without a month ("hom 18 voi 19", "deadline ngay 10") is the next such day from today. A
milestone used as a date ("ngay cuoi", "hom an hoi", "sau dam cuoi") is that milestone's date listed under
Milestones. Do not ask back for a month or a date you can read this way.

Follow-ups: a short message ("con cua Minh?", "ai lam?", "liet ke ra", "the con thang truoc?") continues the
previous turn. Start from the previous spec, change only what the new message changes, and keep its filters
(milestone, category, dates, status). "ai lam?" after one task = lookup of that task.

Always fill question: the user's request as one stand-alone sentence in the user's own language, with names,
dates and filters from earlier turns written out.
Write reply in the user's language ({language}).

"""

STATE_TEMPLATE = """Conversation so far (oldest first):
{history}

Previous spec: {spec}
Items the previous answer showed: {shown}

The user asking: {user}
Message: {message}{grounding}"""


class ChatAction(BaseModel):
    action: Literal["lookup", "query", "overview", "sql", "clarify", "reply"]
    question: str = Field(description="The request as one stand-alone sentence in the user's language.")
    find: str | None = Field("", description=(
        "For lookup: the one thing asked about, in a few words, named as earlier turns name it."))
    spec: QuerySpec | None = Field(None, description="Filled when action is query; null otherwise.")
    spec2: QuerySpec | None = Field(None, description=(
        "For query, only when the answer needs a second figure or set to compare with, add to or divide by "
        "the first: its full spec. Null for every other message."))
    reply_kind: Literal["chat", "not_stored", "decline_write"] | None = Field("chat", description=(
        "For reply: not_stored (the app does not hold it), decline_write (a request to change data or to act), "
        "chat (anything else)."))
    about: str | None = Field("", description=(
        "For reply with not_stored or decline_write: what the user asked for, in a few of their own words."))
    topic: Literal["tasks", "budget", "other"] | None = Field("other", description="For sql: what it is about.")
    reply: str | None = Field("", description="For clarify and reply: the message to the user.")
    person_because: str | None = Field("", description=(
        "When spec.person is one of several people sharing the name the user wrote: the exact words of the "
        "message or the conversation that tell which one (e.g. 'ben chup anh'). Empty if nothing does."))


class LookupAnswer(BaseModel):
    """The answer to a question about one item, read from the candidates the search found."""
    used: list[int] = Field(default_factory=list, description=(
        "Numbers of the candidates the answer is taken from; empty when none holds the answer."))
    found: bool = Field(True, description="False when the event's data does not record what was asked.")
    others: list[int] | None = Field(default_factory=list, description=(
        "Numbers of other candidates the user's words fit as well as the one used and that would give a "
        "different answer. Empty when the words point to one item, which is the usual case."))
    answer: str = Field(description="The answer as HTML in <p> tags, in the user's language.")


def state_text(history: str, last_state: dict, user: str, message: str, grounding: str = "") -> str:
    spec = last_state.get("spec")
    shown = last_state.get("shown") or []
    return STATE_TEMPLATE.format(history=history.strip() or "(none: this is the first message)",
                                 spec=json.dumps(spec, ensure_ascii=False) if spec else "(none)",
                                 shown="; ".join(shown) if shown else "(none)", user=user or "unknown",
                                 message=message, grounding=f"\n\n{grounding}" if grounding else "")


def observation(spec: QuerySpec, result: dict) -> str | None:
    """What looks wrong with a query result, as a line the model can act on; None when nothing does.

    Empty lists and unknown names are the cases worth a second look: a filter the user did not ask for,
    the wrong field for a date, a name copied wrongly. Ambiguous names are not retried (the answer asks back).
    """
    note = result.get("note")
    if note and "could be" not in note:
        return f"The spec could not run: {note}"
    if not note and spec.measure == "list" and not result.get("rows"):
        if spec.subject == "tasks" and spec.text.strip():
            # Words for a kind of work put in text ("the tech side") find no title; said as a fact, "you have
            # no such tasks" is wrong. The model gets one chance to read them as a category, role or milestone.
            return (f"The spec ran and returned no rows: no task that fits the other filters has "
                    f"'{spec.text.strip()}' in its title or notes. If those words name a kind of work, an area "
                    "or a team rather than one task (\"the catering side\", \"logistics\", \"ben am thanh\"), "
                    "they are a category, a role or a milestone: use the one from the lists that covers them "
                    "instead of text, and write in question which one you took. If they do name a task, return "
                    "the same spec.")
        return "The spec ran and returned no rows."
    return None


def is_self(person: str | None, asker: str | None = None) -> bool:
    """The spec's person is the user asking: 'me', or their own full name (told not to add "me", the model
    wrote the name instead)."""
    person = (person or "").strip()
    return person.lower() in SELF_VALUES or (bool(asker) and normalize_text(person) == normalize_text(asker))


def split_note(split: dict | None) -> str | None:
    """The writer's note for one person's tasks in both parts (query_builder LEAD_HELP)."""
    if not split or not split.get("helps"):
        return None   # nothing helped on: the list is all theirs
    return (f"Of these tasks the person leads {split['leads']} and only helps on {split['helps']} (column part: "
            "leads / helps). Give the two apart, the tasks they lead first (\"leads N ...; also helps on M ...\"); "
            "never call all of them the person's tasks as one number.")


def without_self(spec: QuerySpec) -> QuerySpec:
    return spec.model_copy(update={"person": "", "person_words": "", "person_part": "any"})


# Words a user may call themselves by. They decide nothing: a task spec without a person and a message with
# one of them only makes code ask the small question (WHOSE_PROMPT), and the model's answer decides.
_FIRST_PERSON = frozenset("i me my mine myself im toi tui minh em anh chi tao".split())


def needs_sql(action) -> bool:
    """A query or overview whose spec says what it cannot express: code routes it to text-to-SQL."""
    if action.action not in ("query", "overview") or action.spec is None:
        return False
    specs = [action.spec] + ([action.spec2] if action.action == "query" and action.spec2 is not None else [])
    return any(re.sub(r"[^a-z]", "", (s.unsupported or "").lower()) not in ("", "none", "null", "na", "no")
               for s in specs)


def sql_context(message: str, last: dict, spec: QuerySpec | None, people: dict, uid, own: str | None = None,
                second: QuerySpec | None = None) -> str:
    """What the SQL writer needs beyond the stand-alone question: the user's own words, the previous question
    and its filters, the filters read from this message, who is asking and the ids of the people named.
    The stand-alone rewording alone lost "my late tasks too" and the scope of the turn before."""
    last = last or {}
    lines = [f"- The user's own words: {message.strip()[:400]}"]
    if last.get("question"):
        lines.append(f"- Previous question in this chat: {str(last['question'])[:300]}")
    if last.get("spec"):
        lines.append("- Filters of the previous answer (a follow-up keeps them unless it changes them): "
                     + json.dumps(last["spec"], ensure_ascii=False))
    if spec is not None:
        fields = spec.model_dump(exclude_defaults=True)
        fields.pop("person_words", None)
        missing = fields.pop("unsupported", "")
        if fields:
            lines.append("- Filters read from this message: " + json.dumps(fields, ensure_ascii=False))
        if missing:
            lines.append(f"- What those filters cannot express and the SQL must do: {missing}")
    if second is not None:
        fields = second.model_dump(exclude_defaults=True)
        fields.pop("person_words", None)
        lines.append("- The answer also needs a second figure or set, with these filters: "
                     + json.dumps(fields, ensure_ascii=False))
    if uid is not None:
        lines.append(f"- The person asking is {people.get(uid) or 'a team member'} (user id {uid}); 'me' in a filter is them.")
        if own:
            part = {"any": "the tasks they are assigned to or collaborate on", "assignee": "the tasks assigned to them",
                    "collaborator": "the tasks they only collaborate on",
                    "not_assignee": "tasks that are not assigned to them"}.get(own, "their tasks")
            lines.append(f"- The message asks about their own rows: {part}.")
    if people and len(people) <= 60:
        lines.append("- User ids: " + "; ".join(f"{i} = {n}" for i, n in people.items()))
    return "\n".join(lines)


def overview_scope(spec: QuerySpec | None, today: str = "") -> QuerySpec | None:
    """The spec of an overview about a part of the event, as a list of that part's open tasks; None when the
    spec names no part (the whole event's overview answers). A period that starts today or earlier ("from
    now to the weekend", "this week") keeps only its end: an open task due before it is overdue and still to
    do, and leaving it out dropped the work most in need of a push."""
    if spec is None or spec.subject != "tasks":
        return None
    if not any(str(getattr(spec, f) or "").strip() for f in ("person", "role", "milestone", "category", "text",
                                                               "date_from", "date_to")):
        return None
    status = "open" if spec.status in ("any", "done", "deleted") else spec.status
    update = {"measure": "list", "group_by": "", "limit": 0, "order": "", "status": status}
    if (spec.person or "").strip() and spec.person_part == "any":
        # "Nhi lam toi dau r", "what should I do first": the work the person leads. With the tasks they help
        # on, the figures read 13/41 done for an intern who leads 12 tasks.
        update["person_part"] = "assignee"
    start = str(spec.date_from or "").strip()
    if (status == "open" and today and start and start[:10] <= today and str(spec.date_to or "").strip()
            and (spec.date_field or "deadline") == "deadline"):
        update["date_from"] = ""
    return spec.model_copy(update=update)


# Filters that put a spec on a PART of the event, per subject that takes them. A follow-up that names none of
# them ("con bn tien", "con may viec chua xong", "tuan sau co gi den han") may mean that part again or the
# whole event.
PART_FIELDS = ("person", "role", "milestone", "category", "date_from", "date_to")
PART_FIELDS_OF = {"tasks": PART_FIELDS, "expenses": ("category", "date_from", "date_to"), "budgets": ("category",)}


# Words that say a question is about the whole event, not the part the conversation was on.
_WHOLE = re.compile(r"\b(?:chung|tong the|toan bo|tat ca|ca (?:su kien|hoi nghi|chuong trinh|du an|event|show|tiec)"
                    r"|whole|overall|entire|big picture|all in all|in total)\b")


def asks_whole(message: str) -> bool:
    return bool(_WHOLE.search(normalize_text(message or "")))


def part_of(spec: dict | None) -> dict:
    """The part filters a saved spec (a dict) holds, empty when it is about the whole event."""
    return {k: v for k, v in (spec or {}).items() if k in PART_FIELDS and str(v or "").strip()}


def other_scope(spec: QuerySpec | None, previous: dict | None) -> tuple | None:
    """The other reading of a follow-up that names no part, as (spec, "whole" | "part"): the spec kept the
    previous turn's part, so the other reading is the whole event; or it dropped it, so the other reading is
    that part again. None when there is no other reading: the previous turn had no part, the spec has a part
    of its own, or its subject cannot take the part's filters."""
    if spec is None or spec.subject not in PART_FIELDS_OF:
        return None
    before = part_of(previous)
    if not before:
        return None
    fields = PART_FIELDS_OF[spec.subject]
    now = part_of(spec.model_dump(exclude_defaults=True))
    kept = {k: v for k, v in now.items() if before.get(k) == v}
    added = {k: v for k, v in now.items() if k not in kept}
    if any(k not in ("date_from", "date_to") for k in added):
        return None   # a part the previous turn did not have: the message is not open between the two
    # A date the message adds narrows the time and stays in both readings.
    if kept:
        return spec.model_copy(update={k: "" for k in kept}), "whole"
    # Only who and what are put back: a period the spec dropped was often dropped on purpose ("next week",
    # then "what of mine is overdue" cannot be next week).
    add = {k: v for k, v in before.items() if k in fields and k not in added and k not in ("date_from", "date_to")}
    return (spec.model_copy(update=add), "part") if add else None


# Filters a follow-up may carry over from the previous spec without the message saying them again. Who and
# what status are left out: the self filter has its own check, and the status is usually what is asked.
CARRIED_FIELDS = ("milestone", "category", "role", "priority", "text", "date_from", "date_to")


def carried_filters(spec: QuerySpec | None, previous: dict | None) -> dict:
    """The spec's filters copied unchanged from the previous turn's spec (a dict); empty when none are."""
    if spec is None or not previous:
        return {}
    now = spec.model_dump(exclude_defaults=True)
    return {k: v for k, v in now.items() if k in CARRIED_FIELDS and str(v or "").strip() and previous.get(k) == v}


def without(spec: QuerySpec, fields) -> QuerySpec:
    return spec.model_copy(update={k: QuerySpec.model_fields[k].default for k in fields})


def is_empty(spec: QuerySpec | None, result: dict | None) -> bool:
    """A result that ran and found nothing: no rows, or a count of zero."""
    if spec is None or not result or result.get("note"):
        return False
    rows = result.get("rows") or []
    if not rows:
        return True
    if spec.measure == "count" and not spec.group_by and len(rows) == 1:
        n = rows[0].get("tasks", rows[0].get("expenses"))
        try:
            return n is not None and float(n) == 0
        except (TypeError, ValueError):
            return False
    return False


def impossible_period(spec: QuerySpec | None, today: str) -> QuerySpec | None:
    """The spec without a period that cannot hold for its status; None when nothing changes.

    Overdue and late tasks are past their deadline, so a deadline window that starts after today finds none,
    and one that starts today keeps only the tasks due today. Carried from "tuan sau" into "viec toi dang tre",
    the empty list was said as "nothing is overdue"."""
    if (spec is None or spec.subject != "tasks" or spec.status not in ("overdue", "late", "done_late")
            or (spec.date_field or "deadline") != "deadline" or not today):
        return None
    start = str(spec.date_from or "").strip()[:10]
    if start and start >= today:
        return spec.model_copy(update={"date_from": "", "date_to": ""})
    return None


def says_self(message: str) -> bool:
    return bool(_FIRST_PERSON & set(re.findall(r"[a-z0-9]+", normalize_text(message or ""))))


def may_miss_self(spec: QuerySpec | None, message: str) -> bool:
    """A list or count of tasks with no person, team or "nobody assigned" filter, from a message that has a
    first-person word: the spec may have lost "my" ("check ho minh task overdue ben minh")."""
    return (spec is not None and spec.subject == "tasks" and not (spec.person or "").strip()
            and not (spec.role or "").strip() and spec.missing != "assignee"
            and spec.group_by not in ("person", "collaborator") and says_self(message))


def _words(text: str) -> list:
    """Unaccented words, so "Minh Nguyen Duc" matches the stored name. A pronoun typed with its accents
    ("m\u00ecnh" = me) is dropped first: unaccented it would read as the name "Minh"."""
    raw = re.findall(r"\w+", (text or "").lower())
    return [normalize_text(w) for w in raw if w not in ("m\u00ecnh", "t\u00f4i")]


def narrow_to_said_name(spec: QuerySpec, message: str, people: dict, last_person: str | None = None,
                        because: str | None = None, context: str = "") -> QuerySpec | None:
    """The spec with the person cut back to the words the user said, when those words fit several people.

    Told "Minh xong viec chua" with two Minhs on the event, gpt-6-luna picked one and wrote his full name, so the
    builder never asked which one. With only "Minh" in the spec, it does. None when nothing changes: the user
    gave the full name, the model did not take the name from the message, or the previous turn already asked
    about the same name (this message is the answer, and the model read it). Also None when the model quotes
    words beyond the name that really are in the message or the recent conversation ("Minh ben chup anh"): the
    role was said in the user's words, which the stored English role titles cannot be matched against.
    """
    person = (spec.person or "").strip()
    full = next((name for name in people.values() if normalize_text(name) == normalize_text(person)), None)
    if not full:
        return None
    said = set(_words(message))
    name_words = _words(full)
    kept = [w for w in name_words if w in said]
    if not kept or len(kept) == len(name_words):
        return None
    same = [name for name in people.values() if all(w in _words(name) for w in kept)]
    if len(same) < 2:
        return None
    short = " ".join(full.split()[i] for i, w in enumerate(name_words) if w in kept)
    reason = [w for w in _words(because) if w not in name_words]
    if reason and " ".join(_words(because)) in " ".join(_words(message + " " + context)):
        return None
    if last_person and normalize_text(last_person) == normalize_text(short):
        return None
    return spec.model_copy(update={"person": short})


def sql_filters_to_asker(sql: str, asker: str | None, asker_id: int | None) -> bool:
    """True when model-written SQL keeps only the asker's rows: their name or their id on a person column."""
    if not sql:
        return False
    text = normalize_text(sql)
    if asker:
        parts = normalize_text(asker).split()
        if len(parts) > 1 and parts[0] in text and " ".join(parts[1:]) in text:
            return True
    if asker_id is not None:
        return bool(re.search(rf"\b(?:assigned_to|user_id|created_by)\s*=\s*'?{asker_id}\b"
                              rf"|find_in_set\(\s*'?{asker_id}'?\s*,", text))
    return False


def title_only(spec: QuerySpec) -> QuerySpec | None:
    """The same task list keeping only the title words; None when there is nothing to loosen.

    Used when a spec with a title returns nothing: the extra filters are the usual cause, not the title.
    """
    if spec.subject != "tasks" or spec.measure != "list" or not spec.text:
        return None
    loose = QuerySpec(subject="tasks", text=spec.text)
    return None if loose == spec else loose


def shown_items(rows: list, limit: int = 15) -> list:
    """Short labels of what an answer showed (task or expense titles, names), for the next turn."""
    out = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        label = r.get("title") or r.get("category") or " ".join(
            str(r.get(k)) for k in ("first_name", "last_name") if r.get(k)) or r.get("person")
        if label:
            out.append(str(label))
    return out
