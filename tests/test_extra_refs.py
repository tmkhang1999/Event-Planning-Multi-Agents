"""The extra realistic messages (tests/realistic/extra): same shape as the dev2 set, and every reference
is reproduced by its own SQL on the dev2 database. No model call: this only guards the files."""
import json
from collections import Counter
from pathlib import Path

import pytest

REALISTIC = Path(__file__).parent / "realistic"
EXTRA = REALISTIC / "extra"

LANGS = {"vi", "vi_no_diacritics", "en", "mixed"}
KINDS = {"simple", "hard", "follow_up", "ambiguous", "out_of_scope", "noise"}
ACCEPT = {"answer", "ask", "answer_with_assumption", "not_stored", "decline_write", "chat"}
# The values the codebook in behaviour_labels.json allows, field by field.
CODEBOOK = {
    "intent": {"lookup_field", "lookup_note", "check_yesno", "list", "count_sum", "group_rank", "compare_calc",
               "overview", "write_request", "not_stored", "advice_writing", "small_talk", "other"},
    "entity": {"tasks", "people", "money", "milestones", "event", "mixed", "none"},
    "scope": {"self", "named_person", "role_or_group", "one_item", "whole_event", "none"},
    "time": {"none", "absolute", "relative", "milestone_relative", "state"},
    "turn_role": {"first", "refine", "same_topic", "answer_back", "new_topic"},
    "ambiguity": {"none", "shared_name", "missing_referent", "two_meanings", "scope_unclear", "vague"},
}
# The leaf ChatGPT was asked to write -> what its label must say.
LEAF = {
    "overview": lambda lab: lab["intent"] == "overview" and lab["ambiguity"] == "none",
    "advice": lambda lab: lab["intent"] == "advice_writing",
    "role_group": lambda lab: lab["scope"] == "role_or_group",
    "missing_referent": lambda lab: lab["ambiguity"] == "missing_referent",
    "vague": lambda lab: lab["ambiguity"] == "vague",
    "write_request": lambda lab: lab["intent"] == "write_request",
    "not_stored": lambda lab: lab["intent"] == "not_stored",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def refs():
    return load(EXTRA / "refs.json")


@pytest.fixture(scope="module")
def labels():
    return load(EXTRA / "labels.json")["labels"]


@pytest.fixture(scope="module")
def dev2():
    return load(REALISTIC / "dev2" / "refs.json")


@pytest.fixture(scope="module")
def written():
    """The messages as ChatGPT wrote them, with the leaf each was written for."""
    lines = (EXTRA / "chatgpt_messages.jsonl").read_text(encoding="utf-8").splitlines()
    return {m["id"]: m for m in map(json.loads, filter(str.strip, lines))}


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    """The dev2 event (NOW() = 2026-12-03 12:00) and its people, as the references were computed."""
    mp = pytest.MonkeyPatch()
    mp.setenv("REAL_DATA", "dev2")
    mp.syspath_prepend(str(REALISTIC))
    try:
        from real_db import make_real_db
        yield make_real_db(tmp_path_factory.mktemp("extra") / "dev2.sqlite")
    finally:
        mp.undo()


def test_same_keys_as_the_dev2_set(refs, dev2):
    with_ref = next(set(m) for m in dev2 if m["ref"])
    without_ref = next(set(m) for m in dev2 if m["ref"] is None)
    ref_keys = next(set(m["ref"]) for m in dev2 if m["ref"])
    for m in refs:
        assert set(m) == (with_ref if m["ref"] else without_ref), m["id"]
        if m["ref"]:
            assert set(m["ref"]) == ref_keys, m["id"]


def test_ids_are_new_and_sessions_are_whole(refs):
    ids = [m["id"] for m in refs]
    assert len(ids) == len(set(ids)) and all(i.startswith("x") for i in ids)
    known = set(load(REALISTIC / "behaviour_labels.json")["labels"])
    for name in ("data/refs.json", "dev2/refs.json", "heldout/refs.json"):
        known |= {m["id"] for m in load(REALISTIC / name)}
    assert not known & set(ids)
    turns = {}
    for m in refs:
        assert m["id"] == f"{m['session']}-t{m['turn']}"
        turns.setdefault(m["session"], []).append(m["turn"])
    assert all(t == list(range(1, len(t) + 1)) for t in turns.values())
    assert any(len(t) > 1 for t in turns.values()) and any(len(t) == 1 for t in turns.values())


def test_fields_use_the_sets_own_values(refs, dev2, database):
    _, people = database
    roles = {p["first_name"] + " " + p["last_name"]: p["role"]
             for p in load(REALISTIC / "dev2" / "data" / "dataset3.json")["people"]}
    traits = {t for m in dev2 for t in m["traits"]}
    for m in refs:
        assert m["lang"] in LANGS and m["kind"] in KINDS, m["id"]
        assert m["accept"] and set(m["accept"]) <= ACCEPT, m["id"]
        assert set(m["traits"]) <= traits, m["id"]
        assert m["text"].strip() and m["wants"].strip() and m["review"], m["id"]
        assert roles[m["user"]] == m["user_role"], m["id"]  # a person of the dev2 event, with their role
        if m["ref"]:
            assert m["user_id"] == people[m["user"]], m["id"]
    assert {"vi", "vi_no_diacritics", "en"} <= {m["lang"] for m in refs}
    for m in refs:
        if m["lang"] in ("vi_no_diacritics", "en"):
            assert m["text"].isascii(), m["id"]


def test_reference_exists_where_an_answer_is_accepted(refs):
    """As gen_refs.py: a message that may be answered has a reference; one that may not has none."""
    for m in refs:
        answerable = m["kind"] in ("simple", "hard", "follow_up") or "answer_with_assumption" in m["accept"]
        assert (m["ref"] is not None) == answerable, m["id"]
        if m["ref"]:
            ref = m["ref"]
            assert ref["answerable"] is True and ref["sql"].strip() and ref["note"].strip(), m["id"]
            assert ref["error"] is None and ref["alt_error"] is None and ref["rows"], m["id"]
            assert (ref["alt_rows"] is not None) == bool(ref["alt_sql"].strip()), m["id"]
            for sql in (ref["sql"], ref["alt_sql"]):
                assert not sql or "project_id = 7" in sql, m["id"]  # never the decoy project


def plain(rows):
    return json.loads(json.dumps(rows, ensure_ascii=False, default=str))


def test_every_reference_is_reproduced_by_its_sql(refs, database):
    db, _ = database
    checked = 0
    for m in refs:
        ref = m["ref"]
        if not ref:
            continue
        for sql, rows in ((ref["sql"], ref["rows"]), (ref["alt_sql"], ref["alt_rows"])):
            if not sql.strip():
                continue
            got = plain([list(r.values()) for r in db._execute(sql)])
            assert got == rows, f"{m['id']}: the stored rows are not what this SQL returns: {sql}"
            assert "Secret task" not in json.dumps(got), m["id"]
            checked += 1
    assert checked >= 25


def test_overview_references_agree_with_the_overview_module(refs, written, database):
    """The six overview references and overview.event_overview() count the same event the same way."""
    from conftest import import_graph_module
    ov = import_graph_module("modules.services.graphs.event_database.overview")
    db, _ = database
    tasks = ov.event_overview(db, 7)["tasks"]
    rows = [m["ref"]["rows"] for m in refs if written[m["id"]]["leaf"] == "overview"]
    assert len(rows) == 6
    assert all(r == [[tasks["total"], tasks["done"], tasks["open"], tasks["overdue"]]] for r in rows)


def test_text_is_what_chatgpt_wrote(refs, written):
    assert [m["id"] for m in refs] == list(written)
    for m in refs:
        src = written[m["id"]]
        for field in ("session", "turn", "user", "user_role", "lang", "text"):
            assert m[field] == src[field], (m["id"], field)


def test_labels_follow_the_codebook(refs, labels):
    fields = set(next(iter(load(REALISTIC / "behaviour_labels.json")["labels"].values())))
    assert list(labels) == [m["id"] for m in refs]
    by_id = {m["id"]: m for m in refs}
    for mid, lab in labels.items():
        assert set(lab) == fields, mid
        for field, allowed in CODEBOOK.items():
            assert lab[field] in allowed, (mid, field)
        assert isinstance(lab["needs_text"], bool) and isinstance(lab["note"], str), mid
        assert bool(lab["note"]) == (lab["intent"] == "other"), mid
        first = by_id[mid]["turn"] == 1
        assert (lab["turn_role"] == "first") == first, mid
        if by_id[mid]["kind"] == "out_of_scope":
            assert lab["intent"] in ("write_request", "not_stored", "advice_writing", "small_talk", "other"), mid


def test_every_leaf_is_covered_and_labelled_as_written(refs, labels, written):
    by_id = {m["id"]: m for m in refs}
    leaves = Counter(m["leaf"] for m in written.values())
    assert set(leaves) == set(LEAF) and all(n >= 4 for n in leaves.values()), leaves
    for mid, src in written.items():
        assert LEAF[src["leaf"]](labels[mid]), f"{mid} was written as {src['leaf']} but is labelled {labels[mid]}"
        m = by_id[mid]
        if src["leaf"] in ("missing_referent", "vague"):
            # nothing earlier to lean on: a question back (or, for a vague message, a chatty one) is the reply
            assert m["turn"] == 1 and m["kind"] == "ambiguous" and m["ref"] is None, mid
            assert set(m["accept"]) <= {"ask", "chat"} and "ask" in m["accept"], mid
        elif src["leaf"] == "write_request":
            assert m["accept"] == ["decline_write"] and "write_request" in m["traits"], mid
        elif src["leaf"] == "not_stored":
            assert m["accept"] == ["not_stored"] and "not_stored" in m["traits"], mid
        else:
            assert "answer" in m["accept"] and m["ref"], mid
