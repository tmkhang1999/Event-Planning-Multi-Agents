"""Check ChatGPT-written test messages (persona chats or a reviewed set) before they are used.

  python tests/realistic/heldout/check_messages.py <dataset.json> <messages.jsonl> [more.jsonl ...]
Prints problems per line (missing fields, bad ids or values, unknown asker, accept that does not fit kind),
then kind / lang / trait counts per persona and the traits each persona card asked for but did not get.
Exit code 1 when any line has a hard problem, so a bad file is not used by mistake.

The unseen set (ids u<persona 2 digits><session>-t<turn>, unseen/prompts/03_persona_writer.txt) is written
to quotas per kind of question, so its lines also carry intent, turn_role and ambiguity; for it the counts
per persona are compared with the quotas and every difference is printed (soft: the set is still usable,
but the writer should be asked to fix its file before the review step).
"""
import collections
import json
import re
import sys
from pathlib import Path

FIELDS = ("id", "session", "turn", "user", "user_role", "lang", "text", "wants", "kind", "traits", "accept")
LANGS = {"vi", "vi_no_diacritics", "en", "mixed"}
KINDS = {"simple", "hard", "follow_up", "ambiguous", "out_of_scope", "noise"}
ACCEPT = {"answer", "ask", "answer_with_assumption", "not_stored", "decline_write", "chat"}
TRAITS = {"abbrev", "typo", "no_diacritics", "relative_date", "lunar_date", "spoken_amount", "many_rows",
          "negation", "percent", "compare", "multi_question", "description_fact", "deleted", "shared_name",
          "task_or_expense", "self", "favour", "write_request", "not_stored", "collaborators",
          # added for the unseen set
          "exclusion", "top_n", "threshold", "changed_fact", "numbered_title", "empty_result", "correction",
          "regional", "pasted_text"}
# accept values that fit each kind (03_persona_writer.txt, "accept")
# Data questions may also take answer_with_assumption: the blind answer key (step 6) read a few of them as
# having two readings, and accept was widened for those.
_DATA = {"answer", "answer_with_assumption"}
KIND_ACCEPT = {"simple": _DATA, "hard": _DATA, "follow_up": _DATA,
               "ambiguous": {"ask", "answer_with_assumption"}, "out_of_scope": {"not_stored", "decline_write"},
               "noise": {"chat"}}
# traits each persona card must cover (03_persona_writer.txt, PERSONA CARDS)
CARD = {"1": {"percent", "compare", "negation", "description_fact"},
        "2": {"many_rows", "abbrev", "shared_name", "multi_question"},
        "3": {"self", "relative_date", "typo", "favour"},
        "4": {"spoken_amount", "task_or_expense", "not_stored"},
        "5": {"lunar_date", "compare"},
        "6": {"deleted", "relative_date"},
        "7": {"description_fact", "write_request"}}
ID_RE = re.compile(r"^([a-z])(\d)(\d+)-t(\d+)$")  # one letter per set: h = held-out, c = dev2
UNSEEN_ID_RE = re.compile(r"^(u)(\d\d)(\d)-t(\d+)$")  # 12 personas need two digits

# ---- the unseen set: quotas of unseen/prompts/03_persona_writer.txt ----
INTENT_QUOTA = {"list": 5, "lookup_field": 4, "lookup_note": 4, "count_sum": 3, "check_yesno": 2, "group_rank": 2,
                "compare_calc": 2, "overview": 2, "not_stored": 2, "write_request": 2, "small_talk": 2}
TURN_ROLES = {"first", "refine", "same_topic", "answer_back", "new_topic"}
TURN_ROLE_MIN = {"refine": 4, "same_topic": 5, "answer_back": 1}
AMBIGUITIES = {"none", "shared_name", "two_meanings", "scope_unclear", "missing_referent", "vague"}
UNCLEAR_PER_PERSONA = 4
SESSIONS_PER_PERSONA, MESSAGES_PER_PERSONA = 9, 30
UNSEEN_FIELDS = ("intent", "turn_role", "ambiguity")
UNSEEN_CARD = {"01": {"percent", "compare", "negation", "threshold"},
               "02": {"many_rows", "abbrev", "numbered_title"},
               "03": {"self", "relative_date", "typo", "favour", "empty_result"},
               "04": {"spoken_amount", "task_or_expense", "top_n", "threshold", "not_stored"},
               "05": {"compare", "description_fact"},
               "06": {"deleted", "relative_date", "collaborators"},
               "07": {"description_fact", "write_request", "changed_fact"},
               "08": {"multi_question", "percent"},
               "09": {"description_fact", "changed_fact"},
               "10": {"regional", "relative_date", "self"},
               "11": {"exclusion", "top_n", "correction", "empty_result", "not_stored"},
               "12": {"typo", "pasted_text", "favour", "numbered_title"}}


def parse_id(mid: str):
    """(set letter, persona, session number, turn) or None."""
    mm = UNSEEN_ID_RE.match(mid) or ID_RE.match(mid)
    return (mm[1], mm[2], mm[3], int(mm[4])) if mm else None


def kind_of(m: dict) -> set:
    """The kinds the unseen prompt allows for these labels (simple and hard are the writer's call)."""
    if m.get("intent") == "small_talk":
        return {"noise"}
    if m.get("intent") in ("not_stored", "write_request"):
        return {"out_of_scope"}
    if m.get("ambiguity") != "none":
        return {"ambiguous"}
    if m.get("turn_role") in ("refine", "same_topic", "answer_back"):
        return {"follow_up"}
    return {"simple", "hard"}


def unseen_line_problems(m: dict, turn: int) -> list:
    probs = [f"missing {k}" for k in UNSEEN_FIELDS if k not in m]
    if probs:
        return probs
    if m["intent"] not in INTENT_QUOTA:
        probs.append(f"bad intent {m['intent']!r}")
    if m["turn_role"] not in TURN_ROLES:
        probs.append(f"bad turn_role {m['turn_role']!r}")
    elif (m["turn_role"] == "first") != (turn == 1):
        probs.append(f"turn_role {m['turn_role']!r} on turn {turn}")
    if m["ambiguity"] not in AMBIGUITIES:
        probs.append(f"bad ambiguity {m['ambiguity']!r}")
    if not probs and m.get("kind") not in kind_of(m):
        probs.append(f"kind {m.get('kind')!r} does not fit intent/turn_role/ambiguity, expected {sorted(kind_of(m))}")
    return probs


def unseen_quota_problems(ms: list) -> list:
    """What one persona's file is short of or has too much of, worded for the message back to the writer."""
    out = []
    if len(ms) != MESSAGES_PER_PERSONA:
        out.append(f"{len(ms)} messages, want {MESSAGES_PER_PERSONA}")
    sessions = collections.defaultdict(list)
    for m in ms:
        sessions[m.get("session")].append(m.get("turn"))
    if len(sessions) != SESSIONS_PER_PERSONA:
        out.append(f"{len(sessions)} sessions, want {SESSIONS_PER_PERSONA}")
    for name, turns in sorted(sessions.items(), key=lambda kv: str(kv[0])):
        if turns != list(range(1, len(turns) + 1)):
            out.append(f"session {name}: turns {turns} are not 1..n in order")
    intents = collections.Counter(m.get("intent") for m in ms)
    for intent, want in INTENT_QUOTA.items():
        if intents.get(intent, 0) != want:
            out.append(f"intent {intent}: {intents.get(intent, 0)}, want {want}")
    roles = collections.Counter(m.get("turn_role") for m in ms)
    for role, least in TURN_ROLE_MIN.items():
        if roles.get(role, 0) < least:
            out.append(f"turn_role {role}: {roles.get(role, 0)}, want at least {least}")
    unclear = sum(m.get("ambiguity") not in ("none", None) for m in ms)
    if unclear != UNCLEAR_PER_PERSONA:
        out.append(f"unclear messages: {unclear}, want {UNCLEAR_PER_PERSONA}")
    empty = sum("empty_result" in (m.get("traits") or []) for m in ms)
    if empty < 3:
        out.append(f"empty_result questions: {empty}, want at least 3")
    return out
VI_MARKS = re.compile(r"[\u00c0-\u1ef9]")


def main(dataset, files):
    data = json.loads(Path(dataset).read_text(encoding="utf-8"))
    names = {f"{p['first_name']} {p['last_name']}" for p in data["people"]}
    rows, hard = [], 0
    for f in files:
        for n, line in enumerate(Path(f).read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                rows.append((f"{Path(f).name}:{n}", json.loads(line)))
            except json.JSONDecodeError as e:
                print(f"{Path(f).name}:{n} BAD JSON {e}")
                hard += 1
    seen = set()
    by_persona = collections.defaultdict(list)
    for where, m in rows:
        probs = [f"missing {k}" for k in FIELDS if k not in m]
        mid = m.get("id", "")
        mm = parse_id(mid)
        if not mm:
            probs.append(f"bad id {mid!r}")
        elif m.get("session") != f"{mm[0]}{mm[1]}{mm[2]}" or m.get("turn") != mm[3]:
            probs.append("id does not match session/turn")
        if mm and mm[0] == "u":
            probs += unseen_line_problems(m, mm[3])
        if mid in seen:
            probs.append("duplicate id")
        seen.add(mid)
        if m.get("user") not in names:
            probs.append(f"unknown user {m.get('user')!r}")
        if m.get("lang") not in LANGS:
            probs.append(f"bad lang {m.get('lang')!r}")
        elif m["lang"] == "vi_no_diacritics" and VI_MARKS.search(m.get("text", "")):
            probs.append("vi_no_diacritics text has diacritics")
        if m.get("kind") not in KINDS:
            probs.append(f"bad kind {m.get('kind')!r}")
        acc = set(m.get("accept") or [])
        if acc - ACCEPT:
            probs.append(f"bad accept {sorted(acc - ACCEPT)}")
        elif m.get("kind") in KIND_ACCEPT and not acc <= KIND_ACCEPT[m["kind"]]:
            probs.append(f"accept {sorted(acc)} does not fit kind {m['kind']}")
        bad_traits = set(m.get("traits") or []) - TRAITS
        if bad_traits:
            probs.append(f"unknown traits {sorted(bad_traits)} (soft)")
        if probs:
            print(where, mid, "; ".join(probs))
            hard += sum("(soft)" not in p for p in probs)
        if mm:
            by_persona[(mm[0], mm[1])].append(m)
    for letter, p in sorted(by_persona):
        ms = by_persona[(letter, p)]
        kinds = collections.Counter(m.get("kind") for m in ms)
        langs = collections.Counter(m.get("lang") for m in ms)
        traits = collections.Counter(t for m in ms for t in m.get("traits") or [])
        users = collections.Counter(m.get("user") for m in ms)
        missing = sorted((UNSEEN_CARD if letter == "u" else CARD).get(p, set()) - set(traits))
        print(f"P{p}: {len(ms)} msgs, {len({m.get('session') for m in ms})} sessions, users {dict(users)}")
        print(f"   kinds {dict(kinds)}\n   langs {dict(langs)}\n   traits {dict(traits)}")
        if missing:
            print(f"   card traits missing: {missing}")
        if letter == "u":
            if len(users) != 1:
                print(f"   one persona must be one person, found {len(users)}")
            print(f"   intents {dict(collections.Counter(m.get('intent') for m in ms))}")
            for problem in unseen_quota_problems(ms):
                print(f"   quota: {problem}")
    allk = collections.Counter(m.get("kind") for _, m in rows)
    print(f"TOTAL {len(rows)} msgs; kinds {dict(allk)}; hard problems {hard}")
    return hard


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sys.exit(1 if main(sys.argv[1], sys.argv[2:]) else 0)
