"""Checks by code after a query spec has run: does the spec use what the message itself says?

grounding.py finds the dates, amounts and items a message names; the model still writes the spec. On the
realistic logs the model often dropped one of them (a money question answered from the task list, "tuan sau"
with no date filter, a named item missing from the result). Each check here is general: it compares the
spec and its result with the grounding, never with a known test message. A finding is a short line the
action step sees as an observation before it revises the spec; the model may keep its spec when the result
is right after all. No check changes a spec by itself. FIELD_CUES is the coverage table of the spec's
fields: which words in a message mean which field.

decision_findings() does the same one step earlier, for the choice of action (reply / clarify / query).

Also computed_facts(): counts and sums of a result, done in code so the answer model copies numbers
instead of adding them up.
"""
import re
from decimal import Decimal

from utils.vn_parsing import normalize_text

from .grounding import asks_money, no_content  # noqa: F401  (asks_money is used by tests and callers here)


def decision_findings(action: str, message: str, grounded, last: dict) -> str | None:
    """A line for the action step when its choice of action does not fit what code can see; None otherwise.

    Each case is read from the message, the grounding and the previous turn, never from a known test: small
    talk treated as a data question; a question back although the earlier turn settles which candidate is
    meant; a question back on an amount only a few expenses have; a question back on a follow-up that names
    nothing new. The model decides again with the line in view and may keep its choice.
    The follow-up case was first dropped (on the dev logs it fired on 4 questions back graded right, for 1
    wrong). It is back as a product rule: the follow-up is answered from the previous turn and the answer
    opens with the reading taken, so the user corrects it in one message instead of answering a question."""
    last = last or {}
    # After a question back, "da vang" / "ok" answers that question, so it is not small talk.
    if action != "reply" and last.get("action") != "clarify" and no_content(message):
        return ("The message has no words about the event: it is a greeting, an acknowledgement, or a reaction"
                " to your last answer. Use action reply with one short line; if it reacts to your last answer,"
                " say again briefly what you can and cannot do. Do not ask about data the user did not mention.")
    if action != "clarify" or grounded is None:
        return None
    likely = grounded.likely()
    if likely:
        names = "; ".join(f"'{n}'" for n in likely)
        return (f"The message or the earlier turn already points to {names}. Do not ask back: answer for that"
                " one, and write in question which one you took it to mean.")
    shared = grounded.shared_names()
    named = [h for h in grounded.items if h.strong()]
    if shared and len(named) == 1:
        # "Does Trang lead the student ticket task?": the item's own row says which Trang, no need to ask.
        # Only when the message says the item's title: with any loose hit this sent "what is Linh still
        # working on" to the lookup of a task nobody asked about. With no such item the question back stands:
        # a line asking for a query with the bare name instead was tried and the model kept its question on
        # all 7 messages of the three sets, for one more model call each.
        return (f"The message is about one item ('{named[0].row.title}'), and its row says who is on it. Do not"
                " ask which person is meant: use lookup with find = that item and answer from its row.")
    few = [a for a in grounded.amounts if not a.threshold and 2 <= len(a.expenses) <= ASSUME_MAX_PEOPLE + 1]
    if few:
        a = few[0]
        names = "; ".join(f"'{e.title}'" for e in a.expenses)
        return (f"'{a.said}' fits only these expenses: {names}. Listing them answers faster than asking: use"
                f" query, subject expenses, min_amount = max_amount = {a.value:.0f}.")
    if last.get("action") == "lookup" and last.get("shown") and not grounded.names_something():
        # The previous answer was read from one item (no spec to continue): the follow-up is about that item.
        names = "; ".join(f"'{n}'" for n in list(last["shown"])[:3])
        return ("The message names no new person, item, date or amount, and the previous answer was about"
                f" {names}: read it as a follow-up about that. Use lookup with find = that item, and write in"
                " question the full request as you read it (the user is shown that reading). Ask back only if"
                " the message cannot be about it at all.")
    if last.get("spec") and last.get("action") != "clarify" and not grounded.names_something():
        return ("The message names no new person, item, date or amount, and the conversation has a previous"
                " question: read it as a follow-up to that. Start from the previous spec, change only what the"
                " message changes, and write in question the full request as you read it (the user is shown"
                " that reading). Ask back only if the previous spec cannot be continued at all.")
    return None


# When a question has more than one reading (product rule: reliable, fast, comfortable):
#   1. the earlier turn settles it        -> answer, and the answer says which reading was taken
#   2. few candidates and a short answer  -> answer for each of them in one reply
#   3. otherwise                          -> one short question that names the options
# A reading taken by code or by the model after a finding is always shown to the user (assumption_line).
ASSUME_MAX_PEOPLE = 3   # more people than this sharing a name: ask
ASSUME_MAX_ROWS = 10    # more rows than this over all of them: ask, with the size of each option


def assumption_line(lang: str | None, reading: str) -> str:
    """The first line of an answer given for one reading of an open message."""
    reading = (reading or "").strip().rstrip("?.! ")
    if not reading:
        return ""
    if lang == "vi":
        return f"M\u00ecnh hi\u1ec3u c\u00e2u n\u00e0y l\u00e0: {reading}."
    return f"I read this as: {reading}."


def other_reading_line(lang: str | None, other: str) -> str:
    """The last line of an answer whose message had a second reading: the user can pick it with one word.
    The product rule is to answer the likely reading and say the other, not to stop and ask."""
    other = (other or "").strip().rstrip("?.! ")
    if not other:
        return ""
    if lang == "vi":
        return f"N\u1ebfu \u00fd b\u1ea1n l\u00e0 {other}, b\u1ea1n n\u00f3i \u0111\u1ec3 m\u00ecnh xem l\u1ea1i nh\u00e9."
    return f"If you meant {other}, tell me and I will check that instead."


def other_items_line(lang: str | None, titles: list) -> str:
    """The same for a lookup: other items the user's words fit as well as the one the answer was read from."""
    titles = [str(t).strip() for t in titles or [] if str(t or "").strip()][:3]
    if not titles:
        return ""
    return other_reading_line(lang, (" ho\u1eb7c " if lang == "vi" else " or ").join(f'"{t}"' for t in titles))


def small_talk_reply(lang: str | None) -> str:
    """The line code uses when the model twice treats a message with no content as a data question."""
    if lang == "vi":
        return ("M\u00ecnh ch\u01b0a r\u00f5 \u00fd b\u1ea1n. M\u00ecnh xem \u0111\u01b0\u1ee3c c\u00f4ng vi\u1ec7c, chi ph\u00ed, "
                "ng\u00e2n s\u00e1ch v\u00e0 c\u00e1c m\u1ed1c c\u1ee7a s\u1ef1 ki\u1ec7n n\u00e0y (ch\u1ec9 xem, kh\u00f4ng s\u1eeda \u0111\u01b0\u1ee3c d\u1eef li\u1ec7u). "
                "B\u1ea1n c\u1ea7n xem g\u00ec \u1ea1?")
    return ("I'm not sure what you mean. I can look up this event's tasks, expenses, budgets and milestones "
            "(read only, I can't change data). What would you like to see?")


# ---------------------------------------------------------------- words that mean one spec field

# The coverage table of the spec: one row per field whose wording in chat is close to fixed, as
# (field, cue in plain text without accents, "the spec already says it", what to tell the model).
# A cue in the message with the field left out is a finding. Fields with no fixed wording are in NO_CUE
# (names, titles and dates come from grounding instead). tests/test_checks.py keeps the two lists equal to
# QuerySpec's fields, so a field cannot be added without deciding where it belongs.
FIELD_CUES = [
    ("missing", re.compile(
        r"\b(?:chua (?:duoc )?(?:assign|giao|phan cong|phan viec|gan)|chua (?:co )?(?:ai|nguoi) (?:nhan|lam|phu trach|lo)"
        r"|(?:khong|ko|k) (?:co )?(?:ai|nguoi) (?:nhan|lam|phu trach|lo)|unassigned|not (?:yet )?assigned"
        r"|(?:no one|nobody|no owner|no assignee)|without (?:an? )?(?:assignee|owner))\b"),
     lambda s: bool(s.missing) or bool(s.unused) or s.subject == "people",
     "The message asks for what nobody is assigned to: set missing = assignee (and no person)."),
    ("person_part", re.compile(
        r"\b(?:(?:khong|ko|k|chua) phai (?:la )?(?:\w+ ){0,3}(?:phu trach|lam chinh|chinh|lead|owner|assignee)"
        r"|not (?:the )?(?:\w+ ){0,2}(?:assignee|owner|lead|in charge|responsible))\b"),
     lambda s: s.person_part == "not_assignee" or s.group_by == "collaborator" or s.subject == "people",
     "The message asks for tasks where the person is NOT the main assignee: set person and person_part ="
     " not_assignee."),
    ("person", re.compile(
        r"\b(?:phoi hop|ho tro|lam cung|cung lam|tham gia|collaborat\w*|helping|help out|supporting|involv\w+"
        r"|working with|work with)\b"),
     # a named task (text) already shows who is on it; "nobody supports" is missing = collaborators
     lambda s: bool(s.person or s.text or s.missing) or s.group_by in ("person", "collaborator")
     or s.subject == "people",
     "The message asks who works together with whom: set person (and person_part = collaborator when it"
     " asks for tasks the person only supports), or group_by collaborator."),
    ("status", re.compile(
        r"\b(?:qua han|tre han|tre deadline|bi tre|cham tien do|cham deadline|overdue|past due|behind schedule"
        r"|missed (?:the )?deadline|is late|are late|running late)\b"),
     lambda s: s.status in ("overdue", "late", "done_late") or bool(s.date_to),
     "The message asks about lateness: set status (overdue = open and past its deadline, late = any task"
     " past its deadline, done_late = finished after it)."),
    ("priority", re.compile(
        r"\b(?:uu tien (?:cao|thap|trung binh)|khan cap|gap rut|urgent|(?:high|low|medium|top)[ -]priority"
        r"|priority (?:is )?(?:high|low|medium))\b"),
     lambda s: s.priority != "any",
     "The message names a priority: set priority."),
    ("order", re.compile(
        r"\b(?:nhieu|lon|cao|it|nho|thap|som|muon|dat|re|gan)(?: \w+){0,2} nhat\b"
        r"|\b(?:biggest|largest|smallest|highest|lowest|most expensive|cheapest|earliest|soonest|top \d+)\b"),
     lambda s: bool(s.order) or bool(s.group_by) or bool(s.limit) or s.measure != "list",
     "The message asks for the most / least / first of something: set order (and limit), or group_by when it"
     " compares people or categories."),
    ("unsupported", re.compile(
        r"\b(?:bo (?:\w+ ){1,6}ra|loai (?:\w+ ){1,6}ra|tru (?:\w+ ){1,6}ra|ngoai tru|(?:khong|ko|k) (?:tinh|ke)"
        r"|except|excluding|exclude|not counting|other than|apart from|leave out|leaving out)\b"),
     lambda s: bool((s.unsupported or "").strip()),
     "The message leaves some rows out of the answer, and the spec fields cannot exclude rows. Use action sql"
     " and say in question exactly what is left out."),
]
NO_CUE = {"subject", "measure", "group_by", "milestone", "category", "role", "text", "date_from", "date_to",
          "date_field", "over_budget", "unused", "min_amount", "max_amount", "limit",
          "also_person", "not_text",
          "person_words"}   # the model's own note behind person 'me'; chat_action.WHOSE_PROMPT decides, not this


def cue_findings(spec, message: str) -> list:
    """Findings from FIELD_CUES for one spec; [(field, line)]."""
    text = normalize_text(message or "")
    return [(field, line) for field, cue, said, line in FIELD_CUES if cue.search(text) and not said(spec)]


def _overlaps(a_from: str, a_to: str, b_from: str, b_to: str) -> bool:
    a_from, a_to = a_from or "0000-00-00", a_to or "9999-99-99"
    return a_from <= b_to and b_from <= a_to


def _titles(rows: list) -> set:
    return {str(r.get("title") or "").strip().lower() for r in rows if isinstance(r, dict)}


def ignored_findings(spec) -> list:
    """One line when the spec sets filters its subject's query does not read (query_builder.FILTERS_READ).

    Needs no grounding: it compares the spec with what the builder can do, not with the message."""
    if spec is None:
        return []
    from .query_builder import ignored_filters
    ignored = ignored_filters(spec)
    if not ignored:
        return []
    said = ", ".join(f"{k}={v!r}" for k, v in ignored.items())
    return [f"The spec sets {said}, which subject {spec.subject} does not filter by, so the result ignores it."
            " Use the subject and fields that apply it, or action sql if no spec can."]


def spec_findings(spec, result: dict, grounded, message: str) -> list:
    """Lines saying where the spec and its result leave out what the message names. Empty when nothing does,
    when there is no grounding, or when the spec is not a data query."""
    if grounded is None or spec is None or spec.subject in ("none", "event", "people"):
        return []
    found = []
    rows = result.get("rows") or []

    # 1. Money asked, tasks listed: a task row has no amount, so the answer cannot have the number.
    expenses = [h.row for h in grounded.items if h.row.kind == "expense"]
    expenses += [e for a in grounded.amounts if not a.threshold for e in a.expenses]
    if spec.subject == "tasks" and spec.measure != "count" and asks_money(message) and expenses:
        names = "; ".join(dict.fromkeys(f"'{e.title}'" for e in expenses[:3]))
        found.append("The message asks about money, but the spec lists tasks, which have no amounts. Expenses"
                     f" that match its words: {names}. Use subject expenses (text = words of that expense)"
                     " unless the message really asks about the task.")

    # 2. A time the message gives that the spec does not filter on, or filters far from.
    if spec.subject in ("tasks", "expenses") and grounded.dates:
        said = "; ".join(f"'{d.said}' = {d.start}" + (f" to {d.end}" if d.end != d.start else "")
                         for d in grounded.dates[:3])
        if not (spec.date_from or spec.date_to) and spec.status not in ("overdue", "late") and not spec.milestone:
            found.append(f"The message gives a time ({said}) but the spec has no date_from / date_to.")
        elif (spec.date_from or spec.date_to) and not any(
                _overlaps(spec.date_from, spec.date_to, d.start, d.end) for d in grounded.dates):
            found.append(f"The spec's dates ({spec.date_from or '...'} to {spec.date_to or '...'}) do not meet the"
                         f" time the message gives ({said}).")

    # 3. One item the words point to clearly, missing from a listed result. A one-word match is not clear
    # enough ("list" in a title), and words that also name a category or a milestone are a filter.
    kind = {"tasks": ("task",), "expenses": ("expense",)}.get(spec.subject, ())
    strong = [h for h in grounded.items if h.row.kind in kind and h.where == "title" and not h.weak()
              and len(set(h.matched)) >= 2]
    filters = {w for h in grounded.items if h.row.kind in ("category", "milestone") for w in h.matched}
    strong = [h for h in strong if not set(h.matched) <= filters]
    if (spec.measure == "list" and rows and len(strong) == 1 and len(rows) <= 15
            and strong[0].row.title.strip().lower() not in _titles(rows)
            and any(isinstance(r, dict) and "title" in r for r in rows)):
        found.append(f"The message's words point to '{strong[0].row.title}', which is not in the result.")

    # 4. Words with a fixed meaning for one field, and the field left out (FIELD_CUES).
    # (Tried and dropped: "a spec with no filter although the words name an item". On the dev logs it fired
    # on 2 right answers about the whole event and on no wrong one.)
    found += [line for _, line in cue_findings(spec, message)]

    return found


# ---------------------------------------------------------------- numbers computed in code

_SUMMABLE = re.compile(r"amount|total|planned|spent|remaining|budget|cost|count|tasks|sum", re.I)


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        return float(v)
    return None


def computed_facts(rows: list) -> dict:
    """Row count and the sum of each money or count column, so the answer copies them.

    Only columns whose name says they hold an amount or a count, and only when every non-empty value in it
    is a number; ids, years and percentages are not summed. Empty for an empty or non-dict result."""
    if not rows or not all(isinstance(r, dict) for r in rows):
        return {}
    facts = {"rows": len(rows)}
    if len(rows) < 2:
        return facts
    for col in rows[0]:
        if not _SUMMABLE.search(col) or col.endswith("_id") or col == "id" or "percent" in col.lower():
            continue
        vals = [r.get(col) for r in rows if r.get(col) is not None]
        nums = [_num(v) for v in vals]
        if vals and all(n is not None for n in nums):
            total = sum(nums)
            facts[f"sum of {col}"] = int(total) if total == int(total) else round(total, 2)
    return facts
