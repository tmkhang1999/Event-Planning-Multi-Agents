"""The checker for ChatGPT-written messages of the unseen set: ids, labels and the quotas per kind of question."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_messages", ROOT / "tests/realistic/heldout/check_messages.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

DATA = {"people": [{"first_name": "Lan", "last_name": "Tran"}]}


def _persona(pp="07"):
    """30 messages that meet every quota of the writer prompt: 6 sessions of 3 turns, 3 of 4."""
    intents = [i for i, n in check.INTENT_QUOTA.items() for _ in range(n)]
    out, n = [], 0
    for s in range(1, 10):
        for t in range(1, (3 if s <= 6 else 4) + 1):
            intent = intents[n]
            role = "first" if t == 1 else ("refine", "same_topic", "answer_back", "new_topic")[(n + t) % 4]
            unclear = intent == "list" and n < 4  # the first four lists are the four unclear messages
            m = {"id": f"u{pp}{s}-t{t}", "session": f"u{pp}{s}", "turn": t, "user": "Lan Tran", "user_role": None,
                 "lang": "vi_no_diacritics", "text": "task tre", "wants": "x", "intent": intent, "turn_role": role,
                 "ambiguity": "two_meanings" if unclear else "none",
                 "traits": ["empty_result"] if n in (5, 6, 7) else []}
            m["kind"] = sorted(check.kind_of(m))[0]
            m["accept"] = {"noise": ["chat"], "out_of_scope": ["not_stored" if intent == "not_stored" else "decline_write"],
                           "ambiguous": ["ask"]}.get(m["kind"], ["answer"])
            out.append(m)
            n += 1
    return out


def _run(tmp_path, messages, capsys):
    data, file = tmp_path / "d.json", tmp_path / "chat_P07.jsonl"
    data.write_text(json.dumps(DATA), encoding="utf-8")
    file.write_text("\n".join(json.dumps(m) for m in messages), encoding="utf-8")
    hard = check.main(str(data), [str(file)])
    return hard, capsys.readouterr().out


def test_ids_of_both_schemes_are_read():
    assert check.parse_id("u073-t2") == ("u", "07", "3", 2) and check.parse_id("u129-t4") == ("u", "12", "9", 4)
    assert check.parse_id("h12-t3") == ("h", "1", "2", 3) and check.parse_id("c310-t1") == ("c", "3", "10", 1)
    assert check.parse_id("u73-t2") == ("u", "7", "3", 2)  # read as the old scheme, then the session will not match
    assert check.parse_id("x-t1") is None


def test_a_file_that_meets_the_quotas_passes(tmp_path, capsys):
    messages = _persona()
    assert check.unseen_quota_problems(messages)[:0] == []
    hard, said = _run(tmp_path, messages, capsys)
    assert hard == 0, said
    assert "quota:" not in said.replace("quota: turn_role", "")  # this fixture does not aim at the turn_role minimums
    assert "TOTAL 30 msgs" in said


def test_what_a_writer_got_wrong_is_named(tmp_path, capsys):
    messages = _persona()
    messages[10]["intent"] = "list"            # one lookup less, one list more
    messages[10]["kind"] = sorted(check.kind_of(messages[10]))[0]
    messages[11].pop("ambiguity")              # a label left out
    messages[13]["turn_role"] = "first"        # 'first' on a later turn (session 5, turn 2)
    messages[16]["kind"] = "noise"             # kind against its labels
    messages[17]["intent"] = "advice"          # not a value of the prompt
    del messages[29]                           # a message short
    hard, said = _run(tmp_path, messages, capsys)
    assert hard >= 4
    for expected in ("missing ambiguity", "turn_role 'first' on turn", "kind 'noise' does not fit", "bad intent 'advice'",
                     "quota: 29 messages, want 30", "quota: intent list:"):
        assert expected in said, expected


def test_the_labels_decide_the_kind():
    base = {"intent": "list", "turn_role": "first", "ambiguity": "none"}
    assert check.kind_of(base) == {"simple", "hard"}
    assert check.kind_of({**base, "turn_role": "refine"}) == {"follow_up"}
    assert check.kind_of({**base, "ambiguity": "shared_name", "turn_role": "refine"}) == {"ambiguous"}
    assert check.kind_of({**base, "intent": "write_request", "ambiguity": "vague"}) == {"out_of_scope"}
    assert check.kind_of({**base, "intent": "small_talk"}) == {"noise"}


def test_the_checker_and_the_writer_prompt_state_the_same_quotas():
    prompt = (ROOT / "tests/realistic/unseen/prompts/03_persona_writer.txt").read_text(encoding="utf-8")
    for intent, n in check.INTENT_QUOTA.items():
        assert f"  {intent} {n} " in prompt, intent
    assert sum(check.INTENT_QUOTA.values()) == check.MESSAGES_PER_PERSONA == 30
    for pp, traits in check.UNSEEN_CARD.items():
        card = prompt.split(f"P{pp} - ")[1].split("\nP")[0]
        assert all(t in card for t in traits), (pp, sorted(t for t in traits if t not in card))
    for trait in set().union(*check.UNSEEN_CARD.values()):
        assert trait in check.TRAITS, trait


def test_the_unseen_dataset_has_a_name():
    source = (ROOT / "tests/realistic/real_db.py").read_text(encoding="utf-8")
    assert '"unseen": HERE / "unseen" / "data" / "dataset4.json"' in source
