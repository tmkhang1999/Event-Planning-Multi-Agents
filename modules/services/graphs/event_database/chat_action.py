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
  share, "it" with nothing earlier to refer to). Put a short question in reply. Also clarify when the message
  names no item and nothing earlier does ("has it been paid?", "why are some not done?" as a first message),
  or when a word fits two different things in this event's data ("extra costs": overspending or the
  expenses titled as extras; "money left" for a part of the event that has no budget of its own). Do not
  clarify what one reading of the data answers plainly.
- reply: greetings, thanks, complaints, or anything that is not a question about this event's data:
  requests to change data, writing help, advice, things the app does not store (guest RSVPs, weather,
  vendor phone numbers, whether a payment was reconciled or invoiced). Put a short, polite answer in reply.
  Never invent data.

Facts about one task (a time, a quantity, a note, who provides what, what was changed) are written in that
task's description: use query with subject tasks and text = words of that task's title; the answer shows its
description. Facts about the event itself (venue, guest count, dates) come from subject event.

Money: "how much did X cost", "how much extra", "paid how much" about a thing bought or a change is a
question about expenses (subject expenses, text = words of X), not about the task with that name.

"ho c", "giup em", "dum a" (do it for me) is a favour asked, not "my tasks": no person filter for it.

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
Message: {message}{grounding}"""


class ChatAction(BaseModel):
    action: Literal["query", "sql", "clarify", "reply"]
    question: str = Field(description="The request as one stand-alone sentence in the user's language.")
    spec: QuerySpec | None = Field(None, description="Filled when action is query; null otherwise.")
    topic: Literal["tasks", "budget", "other"] | None = Field("other", description="For sql: what it is about.")
    reply: str | None = Field("", description="For clarify and reply: the message to the user.")
    person_because: str | None = Field("", description=(
        "When spec.person is one of several people sharing the name the user wrote: the exact words of the "
        "message or the conversation that tell which one (e.g. 'ben chup anh'). Empty if nothing does."))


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
        return "The spec ran and returned no rows."
    return None


# "ho c", "giup em", "dum a" = "for me": a favour asked, not a question about the asker's own tasks. Removed before
# the cues are read, so "check ho c co task nao..." is not read as "c co task" (do I have tasks).
_FOR_ME = re.compile(rf"\b(?:ho|giup|dum|gium|giup do) {_ME}\b")


def asks_about_self(message: str) -> bool:
    """True when the message says the asker means their own tasks (see _SELF_CUE)."""
    return bool(_SELF_CUE.search(_FOR_ME.sub(" ", normalize_text(message or ""))))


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
