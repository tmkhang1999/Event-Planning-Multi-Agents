"""The grade store of the realistic chat eval (tests/realistic/grade_store.py): no model, no network."""
import importlib
import json
import sys
from pathlib import Path

import pytest

REALISTIC = Path(__file__).resolve().parent / "realistic"


@pytest.fixture()
def gs(tmp_path, monkeypatch):
    monkeypatch.setenv("GRADE_STORE", str(tmp_path / "store.json"))
    sys.path.insert(0, str(REALISTIC))
    import grade_store
    return importlib.reload(grade_store)


def _row(i, answer, **kw):
    return {"id": i, "session": i.split("-")[0], "turn": 1, "kind": "simple", "text": f"question {i}",
            "wants": "the fact", "user": "An", "user_role": "lead", "answer": answer, "trace": {"path": "lookup"}, **kw}


def test_two_graders_then_a_third_only_when_they_disagree(gs):
    assert gs.settled([]) == (None, "none") and gs.needed([]) == 2
    assert gs.settled([["a", "right"]]) == ("right", "single") and gs.needed([["a", "right"]]) == 1
    assert gs.settled([["a", "right"], ["b", "right"]]) == ("right", "agreed")
    open_ = [["a", "right"], ["b", "wrong"]]
    assert gs.settled(open_) == ("wrong", "open") and gs.needed(open_) == 1   # the stricter grade until decided
    assert gs.settled(open_ + [["c", "right"]]) == ("right", "decided") and gs.needed(open_ + [["c", "right"]]) == 0
    assert gs.settled([["a", "right"], ["b", "wrong"], ["c", "partial"]]) == ("partial", "decided")


def test_a_grader_grades_an_answer_once_and_the_text_is_the_key(gs):
    store = {}
    row = _row("s1-t1", "<p>Due  on 01/05.</p>")
    assert gs.add_grade(store, gs.key_of(row), "a", "right") and not gs.add_grade(store, gs.key_of(row), "a", "wrong")
    assert not gs.add_grade(store, gs.key_of(row), "b", "great")           # not a grade
    assert gs.key_of(row) == gs.key_of(_row("s1-t1", "<p>Due on 01/05.</p>"))   # markup and spacing do not count
    assert gs.key_of(row) != gs.key_of(_row("s1-t1", "<p>Due on 02/05.</p>"))


def test_todo_asks_only_for_missing_grades_and_merge_stores_them(gs, tmp_path, capsys):
    run = [_row("s1-t1", "one"), _row("s2-t1", "two"),
           _row("s3-t1", "rows say it", rows_ok=True, trace={"path": "builder"})]
    path = tmp_path / "run.json"
    path.write_text(json.dumps(run), encoding="utf-8")
    store = {}
    gs.add_grade(store, gs.key_of(run[0]), "old", "right")
    gs.save_store(store)
    prefix = str(tmp_path / "g")
    gs.todo(prefix, 2, [str(path)], None)
    who = json.loads((tmp_path / "g_who.json").read_text(encoding="utf-8"))
    assert sorted(who.values()) == sorted([gs.key_of(run[0]), gs.key_of(run[1]), gs.key_of(run[1])])
    sheets = [(tmp_path / f"g_todo_{i}.txt").read_text(encoding="utf-8") for i in (1, 2)]
    assert all(s.count("Q: question s2-t1") == 1 for s in sheets)     # its two grades are on different sheets
    assert "rows say it" not in "".join(sheets)                        # right by rows: no grader
    for i in (1, 2):
        labels = [line.split()[1] for line in sheets[i - 1].splitlines() if line.startswith("## ")]
        (tmp_path / f"g_graded_{i}.json").write_text(json.dumps(
            {k: {"grade": "right" if who[k] == gs.key_of(run[0]) else ("right", "wrong")[i - 1], "reason": "x"}
             for k in labels}), encoding="utf-8")
    gs.merge(prefix, 2)
    store = gs.load_store()
    assert gs.grade_of(store, run[0]) == ("right", "agreed") and gs.grade_of(store, run[1]) == ("wrong", "open")
    assert gs.grade_of(store, run[2]) == ("right", "rows")
    gs.todo(prefix, 2, [str(path)], None)                              # only the tie is left
    assert list(json.loads((tmp_path / "g_who.json").read_text(encoding="utf-8")).values()) == [gs.key_of(run[1])]
