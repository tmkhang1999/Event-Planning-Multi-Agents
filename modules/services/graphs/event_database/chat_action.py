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

# Words showing the asker means their own tasks ("viec cua em", "minh co phai...", "my tasks"). Without one, a
# "me" filter is dropped: on 250 realistic messages gpt-6-luna added it to whole-team questions ("co ai...",
# "cho a so task..." = "show me", "toan bo task") and kept it from an earlier turn. "cho em" counts only at the
# end of a message ("list task decor cho minh"); before a verb it means "show me".
_ME = r"(?:em|minh|toi|tui|anh|a|chi|c|tao|to)"
_SELF_CUE = re.compile(
    rf"\b(?:cua|giao cho|danh cho|phan cho|cung|voi) {_ME}\b"
    rf"|\bcho {_ME}\s*(?:nhe|nha|nhi|voi|a|ak|di|ko|k|khong)?\s*\??$"
    rf"|\b{_ME} (?:con |da |dang |co viec|co task|co phai|co nam|co trong|co duoc|con viec|phai|can lam|phu trach"
    r"|dung ten|lam cung|phoi hop|ho tro|duoc giao|tham gia)"
    r"|\b(?:my|mine|i'm|i am|i have|i need|am i|do i|with me|involving me|assigned to me)\b")

ACTION_PROMPT = """You are the assistant inside an event-planning app. The user chats about ONE event and you can
read its tasks, people, budgets, expenses and milestones (read only: you cannot change anything).

For each message choose one action:
- query: the message asks for this event's data and the spec below can express it. Fill spec.
- sql: it asks for this event's data but the spec cannot express it (a comparison of two periods, a
  percentage, arithmetic across categories, a what-if). Another system writes SQL.
- clarify: you cannot tell what the user means even with the conversation (e.g. a first name two people
  share, "it" with nothing earlier to refer to). Put a short question in reply.
- reply: greetings, thanks, complaints, or anything that is not a question about this event's data:
  requests to change data, writing help, advice, things the app does not store (guest RSVPs, weather,
  vendor phone numbers). Put a short, polite answer in reply. Never invent data.

Facts about one task (a time, a quantity, a note, who provides what, what was changed) are written in that
task's description: use query with subject tasks and text = words of that task's title; the answer shows its
description. Facts about the event itself (venue, guest count, dates) come from subject event.

Set only the filters the message or the previous spec states. Do not add person, status or dates on your
own: "em/minh" alone in a question about a task's facts does not mean "tasks assigned to me", and a question
about one task never needs status open.

Dates: a day without a month ("hom 18 voi 19", "deadline ngay 10") is the next such day from today. A
milestone used as a date ("ngay cuoi", "hom an hoi", "sau dam cuoi") is that milestone's date listed under
Milestones. Do not ask back for a month or a date you can read this way.

Follow-ups: a short message ("con cua Minh?", "ai lam?", "liet ke ra", "the con thang truoc?") continues the
previous turn. Start from the previous spec, change only what the new message changes, and keep its filters
(milestone, category, dates, status). "ai lam?" after one task = people on that task.

Always fill question: the user's request as one stand-alone sentence in the user's own language, with names,
dates and filters from earlier turns written out.
Write reply in the user's language ({language}).

"""

STATE_TEMPLATE = """Conversation so far (oldest first):
{history}

Previous spec: {spec}
Items the previous answer showed: {shown}

The user asking: {user}
Message: {message}"""


class ChatAction(BaseModel):
    action: Literal["query", "sql", "clarify", "reply"]
    question: str = Field(description="The request as one stand-alone sentence in the user's language.")
    spec: QuerySpec | None = Field(None, description="Filled when action is query; null otherwise.")
    topic: Literal["tasks", "budget", "other"] | None = Field("other", description="For sql: what it is about.")
    reply: str | None = Field("", description="For clarify and reply: the message to the user.")


def state_text(history: str, last_state: dict, user: str, message: str) -> str:
    spec = last_state.get("spec")
    shown = last_state.get("shown") or []
    return STATE_TEMPLATE.format(history=history.strip() or "(none: this is the first message)",
                                 spec=json.dumps(spec, ensure_ascii=False) if spec else "(none)",
                                 shown="; ".join(shown) if shown else "(none)", user=user or "unknown",
                                 message=message)


def observation(spec: QuerySpec, result: dict) -> str | None:
    """What looks wrong with a query result, as a line the model can act on; None when nothing does.

    Empty lists and unknown names are the cases worth a second look: a filter the user did not ask for,
    the wrong field for a date, a name copied wrongly. Ambiguous names are not retried (the answer asks back).
    """
    note = result.get("note")
    if note and "could be" not in note:
        return f"The spec could not run: {note}"
    if not note and spec.measure == "list" and not result.get("rows"):
        return "The spec ran and returned no rows."
    return None


def asks_about_self(message: str) -> bool:
    """True when the message says the asker means their own tasks (see _SELF_CUE)."""
    return bool(_SELF_CUE.search(normalize_text(message or "")))


def drop_unasked_self(spec: QuerySpec, message: str, previous_asked_self: bool,
                      asker: str | None = None) -> QuerySpec | None:
    """The spec without a "me" filter that neither this message nor the previous one asked for; None if kept.

    "me" includes the asker's own full name: told not to add "me", the model wrote the name instead.
    """
    person = (spec.person or "").strip()
    is_asker = bool(asker) and normalize_text(person) == normalize_text(asker)
    if person.lower() not in SELF_VALUES and not is_asker:
        return None
    if asks_about_self(message) or previous_asked_self:
        return None
    return spec.model_copy(update={"person": "", "person_part": "any"})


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
