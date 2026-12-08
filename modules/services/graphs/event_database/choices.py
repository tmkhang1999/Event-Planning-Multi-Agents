"""Options the user can pick when a message fits several things in the event's data.

The chat used to ask back in words and let the model read the typed reply. A reply that was still open
("the other Mai") or named nothing in the data went wrong a second time. Here the candidates come from the
data, never from the model; each one carries what the server does when it is picked ("apply"), and a pick
is resolved by its key without the model reading anything.

On the wire (POST /chat):
  request   "accept_options": true                     the client draws buttons (keeps lists out of "message")
            "choice": {"id": <options.id>, "key": <item.key>}        the user picked one
  response  "options": null | {"id", "mode", "question", "allow_text": true,
                               "items": [{"key", "label", "detail", "type"}]}     keys are "1".."n", in order
            "picked": null | {"id", "key"}             the option this turn was answered for, clicked or typed
mode "required": the chat cannot answer without a pick, "message" is the question. mode "suggested":
"message" is an answer and the items are other things the words fit.
The options of a turn are open for the next turn of the same conversation only: they are kept in that
turn's saved state, so any later turn closes them. "apply" stays on the server.
"""
import html
import logging
import os
import re
import secrets

from utils.vn_parsing import normalize_text

logger = logging.getLogger(__name__)

MAX_ITEMS = 6            # more than this is a list to read, not a choice to make
MAX_LABEL_CHARS = 120
MODES = ("required", "suggested")
TYPES = ("person", "task", "expense", "category", "milestone", "role", "reading")
# What a builder field holds, as an item type.
FIELD_TYPE = {"person": "person", "also_person": "person", "category": "category", "milestone": "milestone",
              "role": "role"}

# (English plural, Vietnamese noun) for the question line.
_NOUN = {"person": ("people", "ng\u01b0\u1eddi"), "category": ("budget categories", "h\u1ea1ng m\u1ee5c"),
         "milestone": ("milestones", "m\u1ed1c"), "role": ("roles", "vai tr\u00f2"),
         "task": ("tasks", "c\u00f4ng vi\u1ec7c"), "expense": ("expenses", "kho\u1ea3n chi")}
_ROWS = {"tasks": ("task", "tasks", "c\u00f4ng vi\u1ec7c"), "expenses": ("expense", "expenses", "kho\u1ea3n chi")}


class Expired(Exception):
    """The choice sent is not one of the options open in this conversation (used already, or a later turn
    closed them). The API answers 409 and the user asks again."""


def enabled() -> bool:
    """PLANZ_CHAT_OPTIONS=0 turns options off: the chat asks back in words, as before."""
    return os.getenv("PLANZ_CHAT_OPTIONS", "1").strip().lower() not in ("0", "false", "off", "no")


def item(label, apply: dict, detail: str = "", kind: str = "reading") -> dict:
    return {"label": " ".join(str(label or "").split())[:MAX_LABEL_CHARS],
            "detail": " ".join(str(detail or "").split())[:MAX_LABEL_CHARS],
            "type": kind if kind in TYPES else "reading", "apply": apply}


def make(mode: str, question: str, items: list) -> dict | None:
    """The options of one turn, or None when there is no real choice: fewer than two items to choose from
    for a question back, none for a suggestion, or more than a person can scan (the caller then asks in
    words). Two items with the same label and detail cannot be told apart, so the later one is dropped."""
    seen, kept = set(), []
    for it in items or []:
        # Two expenses can share a title; the date and amount under it still tell them apart.
        name = (_plain(it.get("label")), _plain(it.get("detail")))
        if name[0] and name not in seen:
            seen.add(name)
            kept.append(it)
    if mode not in MODES or len(kept) < (2 if mode == "required" else 1):
        return None
    if len(kept) > MAX_ITEMS:
        if mode == "required":
            logger.info("%s candidates are too many for options; asking in words", len(kept))
            return None
        kept = kept[:MAX_ITEMS]
    return {"id": "ch_" + secrets.token_urlsafe(9), "mode": mode, "question": " ".join((question or "").split()),
            "items": [{"key": str(i + 1), **it} for i, it in enumerate(kept)]}


def public(options: dict | None) -> dict | None:
    """What the client gets: the same options without what a pick does on the server."""
    if not options or not options.get("items"):
        return None
    return {"id": options["id"], "mode": options["mode"], "question": options["question"], "allow_text": True,
            "items": [{k: it.get(k, "") for k in ("key", "label", "detail", "type")} for it in options["items"]]}


def as_html(options: dict, with_list: bool) -> str:
    """The question as the chat message. with_list adds the numbered items, for a client that draws no
    buttons: its user reads the list and types a number or a name."""
    text = f"<p>{html.escape(options['question'])}</p>"
    if not with_list:
        return text
    rows = "".join(f"<li><strong>{html.escape(it['label'])}</strong>"
                   + (f" - {html.escape(it['detail'])}" if it.get("detail") else "") + "</li>"
                   for it in options["items"])
    return f"{text}\n<ol>{rows}</ol>"


def find(options: dict | None, choice_id, key) -> dict:
    """The item a client's pick names. Expired when the id is not the open one or the key is not in it."""
    if not options or str(choice_id or "") != options.get("id"):
        raise Expired("these options are no longer open")
    for it in options.get("items") or []:
        if it.get("key") == str(key or "").strip():
            return it
    raise Expired("no such option")


def typed(options: dict | None, text: str) -> dict | None:
    """The item a typed reply names exactly: its number ("2", "2.", "#2") or its whole label, accents and
    case ignored. A label two items share (a task and an expense of one title) names neither. Anything else
    is a normal message and goes through the chat as before."""
    said = (text or "").strip()
    if not options or not said:
        return None
    items = options.get("items") or []
    number = re.fullmatch(r"#?\s*(\d{1,2})\s*[.)]?", said)
    if number:
        return next((it for it in items if it.get("key") == str(int(number.group(1)))), None)
    want = _plain(said)
    named = [it for it in items if _plain(it.get("label")) == want]
    return named[0] if len(named) == 1 else None


def _plain(text) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", normalize_text(str(text or ""))))


# ---------- wording ----------

def question_several(lang, field: str, said: str) -> str:
    en, vi = _NOUN.get(FIELD_TYPE.get(field, field), ("things", "m\u1ee5c"))
    if lang == "vi":
        return f"\"{said}\" kh\u1edbp v\u1edbi nhi\u1ec1u {vi}. B\u1ea1n mu\u1ed1n ch\u1ecdn m\u1ee5c n\u00e0o?"
    return f"\"{said}\" fits several {en}. Which one do you mean?"


def question_near(lang, field: str, said: str) -> str:
    en, vi = _NOUN.get(FIELD_TYPE.get(field, field), ("things", "m\u1ee5c"))
    if lang == "vi":
        return f"Kh\u00f4ng c\u00f3 {vi} n\u00e0o t\u00ean \"{said}\". \u00dd b\u1ea1n l\u00e0:"
    return f"Nothing among the {en} is called \"{said}\". Did you mean:"


def question_pick(lang) -> str:
    return "Ch\u1ecdn nhanh:" if lang == "vi" else "Quick pick:"


def question_topic(lang) -> str:
    if lang == "vi":
        return "B\u1ea1n mu\u1ed1n m\u00ecnh xem ph\u1ea7n n\u00e0o c\u1ee7a s\u1ef1 ki\u1ec7n?"
    return "Which part of the event would you like me to check?"


def question_scope(lang) -> str:
    return "Ho\u1eb7c xem theo ph\u1ea1m vi kh\u00e1c:" if lang == "vi" else "Or for another scope:"


def question_others(lang) -> str:
    if lang == "vi":
        return "C\u00e2u h\u1ecfi c\u0169ng kh\u1edbp v\u1edbi c\u00e1c m\u1ee5c n\u00e0y. \u00dd b\u1ea1n l\u00e0:"
    return "The question also fits these. Did you mean:"


def rows_detail(lang, subject: str, count) -> str:
    """'14 tasks' under a person's name: how much is behind each option."""
    if count is None or subject not in _ROWS:
        return ""
    one, many, vi = _ROWS[subject]
    return f"{count} {vi}" if lang == "vi" else f"{count} {one if count == 1 else many}"


# ---------- from a name the query builder could not place ----------

def pinned(spec, open_name: dict, label: str):
    """The spec with the open name replaced by one candidate. Only the words that were open change, so
    'Venue | Decor' with 'Decor' open keeps its first half."""
    field, said = open_name["field"], str(open_name.get("said") or "")
    now = str(getattr(spec, field, "") or "")
    return spec.model_copy(update={field: now.replace(said, label) if said and said in now else label})


def asked_about(question: str, said: str, label: str, candidates=()) -> str:
    """The question with the open name replaced by the picked one, so the answer names who or what was
    picked ("Minh has 26 tasks" after picking one of four people says nothing). The question may be the
    model's rewording, which sometimes holds another candidate's full name where the user said one word;
    that name is replaced first. When nothing to replace is found, the pick is added at the end."""
    question, label = str(question or "").strip(), str(label or "").strip()
    if not label or label.lower() in question.lower():
        return question
    for old in sorted({str(c).strip() for c in candidates or ()}, key=len, reverse=True) + [str(said or "").strip()]:
        if not old:
            continue
        swapped, count = re.subn(rf"(?<!\w){re.escape(old)}(?!\w)", lambda _: label, question, count=1,
                                 flags=re.IGNORECASE)
        if count:
            return swapped
    return f"{question} ({label})" if question else label


def people_details(grounded) -> dict:
    """Full name -> role for the people of the event, the one fact that tells two namesakes apart."""
    people = getattr(getattr(grounded, "index", None), "people", None) or []
    return {p.name: p.role for p in people if getattr(p, "role", "")}


def for_open_name(spec, open_name: dict | None, question: str, lang, details: dict | None = None) -> dict | None:
    """Options for a name the builder left open: several rows share it ("several", a question back), or no
    row has it and a few are spelled close to it ("near", a suggestion under the answer). details is
    label -> a short fact shown under it when the row count is not known."""
    if not open_name or open_name.get("field") not in FIELD_TYPE or not open_name.get("candidates"):
        return None
    field, said, how = open_name["field"], open_name.get("said") or "", open_name.get("how")
    sizes, details = open_name.get("sizes") or {}, details or {}
    items = [item(label, {"kind": "spec", "question": asked_about(question, said, label, open_name["candidates"]),
                          "spec": pinned(spec, open_name, label).model_dump(exclude_defaults=True)},
                  rows_detail(lang, spec.subject, sizes.get(label)) or str(details.get(label) or ""),
                  FIELD_TYPE[field])
             for label in open_name["candidates"]]
    if how == "several":
        return make("required", question_several(lang, field, said), items)
    if how == "near":
        return make("suggested", question_near(lang, field, said), items)
    return None


# ---- from items a lookup found, and from a name grounding left open ----

def _item_detail(row: dict) -> str:
    """One short fact that tells two items with similar titles apart."""
    if row.get("kind") == "expense":
        amount = row.get("amount")
        try:
            amount = f"{float(amount):,.0f} {row.get('currency') or ''}".strip()
        except (TypeError, ValueError):
            amount = ""
        return ", ".join(x for x in (str(row.get("expense_date") or "")[:10], amount) if x)
    if row.get("kind") == "task":
        return ", ".join(x for x in (str(row.get("assignee") or "").strip(), str(row.get("deadline") or "")[:10]) if x)
    return str(row.get("due_date") or "")[:10]


def for_items(rows: list, refs: list, question: str, lang) -> dict | None:
    """Suggestions under a lookup's answer: the other items the user's words fit. rows are the full rows the
    answer was read from, refs their {kind, id} in the same order."""
    items = []
    for row, ref in zip(rows or [], refs or []):
        kind = "task" if ref["kind"] == "deleted_task" else ref["kind"]
        items.append(item(row.get("title"), {"kind": "item", "question": question, "item": ref},
                          _item_detail({**row, "kind": kind}), kind))
    return make("suggested", question_others(lang), items)


def for_people(grounded, lang) -> dict | None:
    """Suggestions under a question the model asked back, when the message has a name that several people
    share: picking one sends that person's full name as the reply, the one answer that cannot be misread."""
    for hit in getattr(grounded, "people", None) or []:
        people = list(getattr(hit, "candidates", None) or [])
        if getattr(hit, "likely", None) is None and len(people) >= 2:
            return make("suggested", question_several(lang, "person", hit.said),
                        [item(p.name, {"kind": "say", "text": p.name}, p.role, "person") for p in people])
    return None


def for_named(text: str, people, lang) -> dict | None:
    """Suggestions under a question the model asked back in its own words, when that question names two or
    more people of this event in full ("Minh Tran Duc or Minh Vo Nhat?"). Grounding reads a name by its
    place in the sentence and misses some, so the question itself is read too. Every option is a person
    found in the data; a name the model made up matches nobody and is never offered."""
    said = normalize_text(text or "")
    found = []
    for p in people or []:
        name = normalize_text(getattr(p, "name", "") or "")
        if len(name.split()) < 2:   # one word alone is too often an ordinary word
            continue
        hit = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", said)
        if hit:
            found.append((hit.start(), p))
    if len(found) < 2:
        return None
    return make("suggested", question_pick(lang),
                [item(p.name, {"kind": "say", "text": p.name}, getattr(p, "role", "") or "", "person")
                 for _, p in sorted(found, key=lambda x: x[0])])


def for_topics(figures: dict, asker: str | None, lang) -> dict | None:
    """A question back for a first message that names nothing ("sao r a", "any news?"): the parts of the event
    the user most likely means, each with what the data shows for it, so one pick asks a clear question.
    figures is overview.event_overview(); a part the data has nothing for is not offered."""
    vi = lang == "vi"
    tasks, budget, soon = figures.get("tasks") or {}, figures.get("budget") or {}, figures.get("due_soon") or {}
    items = []
    if tasks.get("total"):
        items.append(item(
            "T\u00ecnh h\u00ecnh chung c\u1ee7a s\u1ef1 ki\u1ec7n" if vi else "How the event is going",
            {"kind": "say", "text": "T\u00ecnh h\u00ecnh chung c\u1ee7a s\u1ef1 ki\u1ec7n th\u1ebf n\u00e0o?" if vi
             else "How is the event going overall?"},
            f"{tasks['done']}/{tasks['total']} vi\u1ec7c \u0111\u00e3 xong, {tasks.get('overdue', 0)} vi\u1ec7c tr\u1ec5 h\u1ea1n" if vi
            else f"{tasks['done']} of {tasks['total']} tasks done, {tasks.get('overdue', 0)} overdue"))
    mine = next((r for r in figures.get("people") or [] if asker and r.get("person") == asker), None)
    if mine and mine.get("open"):
        items.append(item(
            "Vi\u1ec7c c\u1ee7a t\u00f4i" if vi else "My tasks",
            {"kind": "say", "text": "Vi\u1ec7c c\u1ee7a t\u00f4i c\u00f2n nh\u1eefng g\u00ec?" if vi
             else "What are my open tasks?"},
            f"{mine['open']} vi\u1ec7c ch\u01b0a xong, {mine.get('overdue', 0)} vi\u1ec7c tr\u1ec5 h\u1ea1n" if vi
            else f"{mine['open']} open, {mine.get('overdue', 0)} overdue", "person"))
    if budget.get("total_budget"):
        share = budget.get("percent_spent")
        items.append(item(
            "Ng\u00e2n s\u00e1ch v\u00e0 chi ph\u00ed" if vi else "Budget and spending",
            {"kind": "say", "text": "Ng\u00e2n s\u00e1ch \u0111\u00e3 chi bao nhi\u00eau, c\u00f2n l\u1ea1i bao nhi\u00eau?" if vi
             else "How much of the budget is spent and how much is left?"},
            (f"\u0111\u00e3 chi {share:g}% ng\u00e2n s\u00e1ch" if vi else f"{share:g}% of the budget spent")
            if share is not None else "", "category"))
    if soon.get("count"):
        days = soon.get("days", 7)
        items.append(item(
            "H\u1ea1n s\u1eafp t\u1edbi" if vi else "Upcoming deadlines",
            {"kind": "say", "text": f"Nh\u1eefng vi\u1ec7c n\u00e0o \u0111\u1ebfn h\u1ea1n trong {days} ng\u00e0y t\u1edbi?" if vi
             else f"Which tasks are due in the next {days} days?"},
            f"{soon['count']} vi\u1ec7c \u0111\u1ebfn h\u1ea1n trong {days} ng\u00e0y t\u1edbi" if vi
            else f"{soon['count']} tasks due in the next {days} days", "task"))
    return make("required", question_topic(lang), items)


def for_scope(spec, which: str, label: str, question: str, lang, detail: str = "") -> dict | None:
    """The other scope of a follow-up answered for one reading (chat_action.other_scope): one suggestion that
    runs the other spec. which "whole" = the whole event, "part" = the part named by label."""
    vi = lang == "vi"
    if which == "whole":
        name = "C\u1ea3 s\u1ef1 ki\u1ec7n" if vi else "The whole event"
    else:
        name = f"Ch\u1ec9 {label}" if vi else f"Only {label}"
    said = f"{question} ({name.lower()})"
    return make("suggested", question_scope(lang),
                [item(name, {"kind": "spec", "spec": spec.model_dump(exclude_defaults=True), "question": said,
                             "text": said}, detail)])
