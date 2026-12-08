"""The query builder against the gold specs of the realistic events: a gold spec must return the reference rows.

No model and no network: this is the "build" stage of tests/realistic/stage_eval.py as a regression test, so a
change to the builder that breaks a question it could answer fails here, not in a paid run."""
import json
import sys
from pathlib import Path

import pytest

REALISTIC = Path(__file__).resolve().parent / "realistic"


@pytest.mark.parametrize("name", ["dev", "dev2"])
def test_gold_specs_return_the_reference_rows(name, monkeypatch):
    monkeypatch.setenv("REAL_DATA", name)
    sys.path.insert(0, str(REALISTIC))
    import stage_eval
    gold = json.loads(stage_eval.GOLD.read_text(encoding="utf-8"))["specs"]
    ids = {m["id"] for m in stage_eval.messages()}
    # 'doubt' marks a reference with other columns, another tie rule or a likely mistake: not a builder bug
    sure = {i: g["spec"] for i, g in gold.items() if i in ids and g.get("spec") and not g.get("doubt")}
    assert len(sure) >= 25, f"too few gold specs for {name}: {len(sure)}"
    result = stage_eval.run_specs(sure, verbose=False)
    missed = {i: note for i, (ok, note) in result.items() if not ok}
    assert not missed, f"{len(missed)} gold specs no longer return the reference rows: {missed}"
