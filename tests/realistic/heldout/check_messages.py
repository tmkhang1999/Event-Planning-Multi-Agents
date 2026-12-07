"""Check ChatGPT-written test messages (persona chats or the reviewed held-out set) before they are used.

  python tests/realistic/heldout/check_messages.py <dataset.json> <messages.jsonl> [more.jsonl ...]
Prints problems per line (missing fields, bad ids or values, unknown asker, accept that does not fit kind),
then kind / lang / trait counts per persona and the traits each persona card asked for but did not get.
Exit code 1 when any line has a hard problem, so a bad file is not used by mistake.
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
          "task_or_expense", "self", "favour", "write_request", "not_stored", "collaborators"}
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
        mm = ID_RE.match(mid)
        if not mm:
            probs.append(f"bad id {mid!r}")
        elif m.get("session") != f"{mm[1]}{mm[2]}{mm[3]}" or m.get("turn") != int(mm[4]):
            probs.append("id does not match session/turn")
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
            by_persona[mm[2]].append(m)
    for p in sorted(by_persona):
        ms = by_persona[p]
        kinds = collections.Counter(m.get("kind") for m in ms)
        langs = collections.Counter(m.get("lang") for m in ms)
        traits = collections.Counter(t for m in ms for t in m.get("traits") or [])
        users = collections.Counter(m.get("user") for m in ms)
        missing = sorted(CARD.get(p, set()) - set(traits))
        print(f"P{p}: {len(ms)} msgs, {len({m.get('session') for m in ms})} sessions, users {dict(users)}")
        print(f"   kinds {dict(kinds)}\n   langs {dict(langs)}\n   traits {dict(traits)}")
        if missing:
            print(f"   card traits missing: {missing}")
    allk = collections.Counter(m.get("kind") for _, m in rows)
    print(f"TOTAL {len(rows)} msgs; kinds {dict(allk)}; hard problems {hard}")
    return hard


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sys.exit(1 if main(sys.argv[1], sys.argv[2:]) else 0)
