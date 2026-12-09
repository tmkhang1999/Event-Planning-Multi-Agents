"""Offline evaluator contracts. These tests never import the chatbot or call a model."""
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "answer_eval_v2", Path(__file__).resolve().parents[1] / "evals" / "answer_eval.py")
ev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ev)


def row(mid="s1-t1", **changes):
    return {"id": mid, "session": "s1", "turn": 1, "kind": "simple", "lang": "en",
            "text": "How many open tasks?", "wants": "Give the count of open tasks.",
            "ref": {"rows": [[3]]}, "answer": "There are 3 open tasks.",
            "trace": {"path": "builder"}, "rows_ok": True, **changes}


def grade(**changes):
    return {"content": "right", "language": "pass", "interaction": "pass",
            "reply_type": "answer", "unsupported_claim": False,
            "unnecessary_clarification": False, "resolved": True, "reference_issue": False,
            "reason": "The count and scope match the reference.", **changes}


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def prepared(tmp_path, rows=None, other=None, **kwargs):
    paths = [save(tmp_path / "run-a.json", rows or [row()])]
    if other is not None:
        paths.append(save(tmp_path / "run-b.json", other))
    out = tmp_path / "packet"
    packet = ev.prepare(paths, out, "development-event", "2026-12-03", **kwargs)
    return out, packet


def reviews(tmp_path, packet, grades):
    store = tmp_path / "grades-v2.json"
    for who, decisions in grades.items():
        path = save(tmp_path / f"{who}.json", {"packet_id": packet["packet_id"], "grades": decisions})
        ev.merge(tmp_path / "packet" / "packet.json", path, who, store)
    return store


def result(out, store):
    return ev.report(out / "packet.json", out / "private_map.json", store)


def test_matching_rows_do_not_certify_an_incorrect_final_answer(tmp_path):
    out, packet = prepared(tmp_path, [row(answer="There are no open tasks.")])
    labels = {k: grade(content="wrong", unsupported_claim=True, resolved=False) for k in packet["items"]}
    store = reviews(tmp_path, packet, {"a": labels, "b": labels})
    r = result(out, store)["runs"][0]
    assert r["data_rows_match_only"]["rate"] == 1
    assert r["strict_right"]["rate"] == 0
    assert r["unsupported_claims"]["count"] == 1


def test_language_failure_is_separate_from_correct_content(tmp_path):
    out, packet = prepared(tmp_path, [row(lang="vi_no_diacritics", text="con bao nhieu viec")])
    case = next(iter(packet["items"].values()))["case"]
    assert case["expected_language"] == "vi"
    labels = {k: grade(language="fail") for k in packet["items"]}
    r = result(out, reviews(tmp_path, packet, {"a": labels, "b": labels}))["runs"][0]
    assert r["content_right"]["count"] == 1 and r["strict_right"]["count"] == 0
    assert r["slices"]["language"]["vi_no_diacritics"]["language_pass"]["rate"] == 0


def test_missing_reviews_are_pending_not_wrong_or_safe(tmp_path):
    out, _ = prepared(tmp_path, [row(trace={"path": "clarify"})])
    r = result(out, tmp_path / "absent.json")["runs"][0]
    assert r["pending"] == 1 and r["strict_right"]["rate"] is None
    assert r["unsupported_claims"]["rate"] is None and r["meets_85_strict"] is None


def test_unsupported_claims_on_overview_or_reply_are_counted(tmp_path):
    out, packet = prepared(tmp_path, [row(trace={"path": "reply"})])
    labels = {k: grade(content="partial", unsupported_claim=True) for k in packet["items"]}
    r = result(out, reviews(tmp_path, packet, {"a": labels, "b": labels}))["runs"][0]
    assert r["unsupported_claims"]["count"] == 1


def test_full_answer_and_both_sides_of_history_are_preserved(tmp_path):
    long = "Long answer. " * 300
    out, packet = prepared(tmp_path, [row(score=False, answer=long),
        row("s1-t2", turn=2, text="What about next week?", answer=long)])
    assert len(packet["items"]) == 1
    case = next(iter(packet["items"].values()))["case"]
    assert case["answer"] == long
    assert case["earlier"] == [{"role": "user", "text": "How many open tasks?"},
                               {"role": "assistant", "text": long}]
    assert case["reference_date"] == "2026-12-03"
    assert "rows_ok" not in case and "path" not in case and "query" not in case
    assert "run-a.json" not in (out / "packet.json").read_text()


@pytest.mark.parametrize("change", [
    {"ref": {"rows": [[9]]}}, {"lang": "vi"}, {"wants": "Count completed tasks."},
    {"text": "How many completed tasks?"},
])
def test_changed_expectations_invalidate_cached_grades(tmp_path, change):
    run = save(tmp_path / "run.json", [row()])
    a = ev.prepare([run], tmp_path / "a", "dev", "2026-12-03")
    save(run, [row(**change)])
    b = ev.prepare([run], tmp_path / "b", "dev", "2026-12-03")
    assert next(iter(a["items"].values()))["fingerprint"] != next(iter(b["items"].values()))["fingerprint"]


def test_context_and_reference_date_invalidate_cache(tmp_path):
    run = save(tmp_path / "run.json", [row(score=False), row("s1-t2", turn=2)])
    a = ev.prepare([run], tmp_path / "a", "dev", "2026-12-03")
    save(run, [row(score=False, answer="A different prior answer"), row("s1-t2", turn=2)])
    b = ev.prepare([run], tmp_path / "b", "dev", "2026-12-03")
    c = ev.prepare([run], tmp_path / "c", "dev", "2026-12-04")
    fingerprints = [next(iter(p["items"].values()))["fingerprint"] for p in (a, b, c)]
    assert len(set(fingerprints)) == 3


def test_same_reviewer_cannot_cast_twice_or_change_a_vote(tmp_path):
    _, packet = prepared(tmp_path)
    labels = {k: grade() for k in packet["items"]}
    store = reviews(tmp_path, packet, {"a": labels})
    path = tmp_path / "a.json"
    assert ev.merge(tmp_path / "packet/packet.json", path, "a", store) == 0
    before = store.read_bytes()
    save(path, {"packet_id": packet["packet_id"], "grades": {k: grade(language="fail") for k in labels}})
    with pytest.raises(ValueError, match="overwrite"):
        ev.merge(tmp_path / "packet/packet.json", path, "a", store)
    assert store.read_bytes() == before


def test_disagreement_requires_third_matching_review():
    a, b = grade(), grade(content="partial")
    assert ev.settled({"a": a})[1] == "missing_reviews"
    assert ev.settled({"a": a, "b": b})[1] == "disagreement"
    assert ev.settled({"a": a, "b": b, "c": grade(reason="Independent evidence")})[1] == "settled"
    assert ev.settled({"a": a, "b": b, "c": grade(content="wrong")})[1] == "disagreement"


def test_reference_doubt_is_not_majority_voted_away():
    assert ev.settled({"a": grade(), "b": grade(), "c": grade(reference_issue=True)})[1] == "reference_issue"


@pytest.mark.parametrize("changes", [
    {"unsupported_claim": "false"}, {"unsupported_claim": True},
    {"unnecessary_clarification": True}, {"reply_type": "ask"}, {"reply_type": "not_stored"},
])
def test_contradictory_or_malformed_reviews_are_rejected(changes):
    with pytest.raises(ValueError):
        ev.validate_grade(grade(**changes))


def test_legacy_store_and_edited_packets_are_rejected(tmp_path):
    out, packet = prepared(tmp_path)
    legacy = save(tmp_path / "legacy.json", {"s1|hash": [["a", "right"]]})
    with pytest.raises(ValueError, match="legacy"):
        ev.load_store(legacy)
    packet["items"]["k0001"]["case"]["answer"] = "Changed after freezing"
    save(out / "packet.json", packet)
    with pytest.raises(ValueError, match="edited"):
        ev.checked_packet(out / "packet.json")


@pytest.mark.parametrize("rows", [[row(), row()], [row(turn=2)], [row(lang="unknown")]])
def test_invalid_runs_fail_before_creating_packet(tmp_path, rows):
    run = save(tmp_path / "run.json", rows)
    with pytest.raises(ValueError):
        ev.prepare([run], tmp_path / "packet", "dev", "2026-12-03")
    assert not (tmp_path / "packet").exists()


def test_paired_runs_require_same_tasks_and_complete_id_sets(tmp_path):
    a = save(tmp_path / "a.json", [row()])
    b = save(tmp_path / "b.json", [row("s2-t1", session="s2")])
    with pytest.raises(ValueError, match="identical scored ids"):
        ev.prepare([a, b], tmp_path / "packet", "dev", "2026-12-03")
    save(b, [row(text="A different task")])
    with pytest.raises(ValueError, match="different user tasks"):
        ev.prepare([a, b], tmp_path / "packet", "dev", "2026-12-03")


def test_frozen_behaviour_contract_and_mixed_language_policy(tmp_path):
    contract = {"version": ev.VERSION, "reviewed": False,
                "cases": {"s1-t1": {"expected_language": "vi", "behaviours": ["ownership"],
                                      "family": "owner-1", "relation": "contrast"}}}
    path = save(tmp_path / "contract.json", contract)
    with pytest.raises(ValueError, match="review expectations"):
        ev.load_expectations(path)
    contract["reviewed"] = True
    save(path, contract)
    out, packet = prepared(tmp_path, [row(lang="mixed")], expectations=path)
    case = packet["items"]["k0001"]["case"]
    assert case["expected_language"] == "vi"
    labels = {k: grade() for k in packet["items"]}
    r = result(out, reviews(tmp_path, packet, {"a": labels, "b": labels}))["runs"][0]
    assert r["slices"]["behaviour"]["ownership"]["total"] == 1
    assert r["slices"]["family"]["owner-1"]["strict_right"]["count"] == 1


def test_comparison_counts_only_adjudicated_pairs(tmp_path):
    out, packet = prepared(tmp_path, other=[row(answer="There are 9 tasks.")])
    labels = {k: grade(content="wrong", resolved=False) if "9 tasks" in v["case"]["answer"] else grade()
              for k, v in packet["items"].items()}
    store = reviews(tmp_path, packet, {"a": labels})
    assert result(out, store)["comparisons"][0]["paired_reviewed"] == 0
    reviews(tmp_path, packet, {"b": labels})
    comparison = result(out, store)["comparisons"][0]
    assert comparison["paired_reviewed"] == 1 and comparison["became_not_right"] == 1


def test_correct_clarification_is_not_resolved_task_or_answered_coverage(tmp_path):
    out, packet = prepared(tmp_path, [row(kind="ambiguous", answer="Which team do you mean?")])
    labels = {k: grade(reply_type="ask", resolved=False) for k in packet["items"]}
    r = result(out, reviews(tmp_path, packet, {"a": labels, "b": labels}))["runs"][0]
    assert r["strict_right"]["count"] == 1
    assert r["resolved_correctly"]["count"] == 0
    assert r["answered_coverage"]["count"] == 0
    assert r["strict_right_when_answered"]["rate"] is None


def test_existing_packet_directory_is_never_overwritten(tmp_path):
    out, _ = prepared(tmp_path)
    before = (out / "packet.json").read_bytes()
    with pytest.raises(ValueError, match="immutable"):
        ev.prepare([tmp_path / "run-a.json"], out, "dev", "2026-12-03")
    assert (out / "packet.json").read_bytes() == before


def test_sheets_partition_all_cases_and_adjudication_shows_no_peer_votes(tmp_path):
    out, packet = prepared(tmp_path, [row(), row("s2-t1", session="s2", answer="Another answer")])
    directory = tmp_path / "sheets"
    assert ev.sheets(out / "packet.json", directory, size=1) == 2
    labels = []
    for path in directory.glob("sheet-*.json"):
        sheet = json.loads(path.read_text())
        labels.extend(sheet["items"])
        assert sheet["packet_id"] == packet["packet_id"] and "votes" not in sheet
    assert sorted(labels) == sorted(packet["items"])
    first, second = sorted(packet["items"])
    store = reviews(tmp_path, packet, {"a": {first: grade(), second: grade()},
                                      "b": {first: grade(content="partial"), second: grade()}})
    third = tmp_path / "third"
    assert ev.sheets(out / "packet.json", third, disagreements=store) == 1
    assert list(json.loads((third / "sheet-001.json").read_text())["items"]) == [first]


def test_unaccepted_response_type_cannot_silently_pass_interaction(tmp_path):
    _, packet = prepared(tmp_path)
    with pytest.raises(ValueError, match="unaccepted"):
        reviews(tmp_path, packet, {"a": {"k0001": grade(reply_type="ask", resolved=False)}})


def test_offline_cli_prepare_sheets_merge_report_and_no_overwrite(tmp_path):
    run = save(tmp_path / "run.json", [row()])
    out = tmp_path / "packet"
    assert ev.main(["prepare", str(out), "--run", str(run), "--dataset", "dev", "--today", "2026-12-03"]) == 0
    assert ev.main(["sheets", str(out / "packet.json"), str(tmp_path / "sheets"), "--size", "1"]) == 0
    packet = json.loads((out / "packet.json").read_text())
    review = save(tmp_path / "review.json", {"packet_id": packet["packet_id"], "grades": {"k0001": grade()}})
    store = tmp_path / "store.json"
    for who in ("a", "b"):
        assert ev.main(["merge", str(out / "packet.json"), str(review), "--reviewer", who, "--store", str(store)]) == 0
    report = tmp_path / "report.json"
    args = ["report", str(out / "packet.json"), str(out / "private_map.json"), "--store", str(store), "--out", str(report)]
    assert ev.main(args) == 0
    assert json.loads(report.read_text())["runs"][0]["strict_right"]["rate"] == 1
    before = report.read_bytes()
    assert ev.main(args) == 2 and report.read_bytes() == before


def test_event_data_reaches_every_sheet_and_is_part_of_the_vote_key(tmp_path):
    data = save(tmp_path / "event.json", {"project": {"title": "Event A"}})
    out, packet = prepared(tmp_path, data=[f"dev={data}"])
    assert packet["event_data"]["dev"]["file"] == "event-dev.json"
    ev.sheets(out / "packet.json", tmp_path / "sheets", 20)
    sheet = json.loads((tmp_path / "sheets" / "sheet-001.json").read_text(encoding="utf-8"))
    assert sheet["event_data"] == {"dev": "event-dev.json"}
    assert (tmp_path / "sheets" / "event-dev.json").read_bytes() == data.read_bytes()
    plain = ev.prepare([tmp_path / "run-a.json"], tmp_path / "plain", "development-event", "2026-12-03")
    assert {i["fingerprint"] for i in plain["items"].values()} != {i["fingerprint"] for i in packet["items"].values()}


def test_event_data_edited_after_preparation_is_refused(tmp_path):
    data = save(tmp_path / "event.json", {"project": {"title": "Event A"}})
    out, _ = prepared(tmp_path, data=[f"dev={data}"])
    (out / "event-dev.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="changed after preparation"):
        ev.sheets(out / "packet.json", tmp_path / "sheets", 20)


def test_event_data_needs_a_name(tmp_path):
    with pytest.raises(ValueError, match="name=path"):
        prepared(tmp_path, data=[str(tmp_path / "event.json")])
