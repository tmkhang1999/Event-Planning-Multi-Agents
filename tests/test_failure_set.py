"""Deterministic part of the failure set: no LLM, no network, runs in under a second."""
from datetime import date

import pytest

from conftest import cases
from modules.services.schedule_ops import apply_updates, budget_check, DEFAULT_HEADER, TABLE_NAMES
from utils.vn_dates import parse_event_dates, parse_relative_offset
from utils.vn_parsing import parse_vnd_range, parse_effort_hours, is_sensitive_topic


@pytest.mark.parametrize("case", cases("amount"))
def test_amount(case):
    got = parse_vnd_range(case["input"])
    expect = case["expect"]
    if expect is None:
        assert got is None
    else:
        assert got == pytest.approx(tuple(expect))


@pytest.mark.parametrize("case", cases("effort"))
def test_effort(case):
    got = parse_effort_hours(case["input"])
    assert got == (None if case["expect"] is None else pytest.approx(case["expect"]))


@pytest.mark.parametrize("case", cases("tone"))
def test_tone(case):
    assert is_sensitive_topic(case["input"]) is case["expect"]


@pytest.mark.parametrize("case", cases("edit"))
def test_edit(case):
    tables, problems = apply_updates({"before_event_day": case["table"]}, case["updates"])
    table, expect = tables["before_event_day"], case["expect"]
    assert len(table) == expect["rows"]
    assert len(table) - 2 == expect["tasks"]
    assert table[0] == case["table"][0]
    assert table[-1][0] == "Total"
    assert table[-1][3] == expect["cost_total"]
    assert table[-1][1] == expect["effort_total"]
    assert len(problems) == expect["problems"], problems
    if "last_task" in expect:
        assert table[-2][0] == expect["last_task"]
    # Untouched tables still get a header and a Total row.
    for name in TABLE_NAMES:
        assert tables[name][-1][0] == "Total"


@pytest.mark.parametrize("case", cases("budget"))
def test_budget(case):
    rows = [[f"task {i}", "1", "", c] for i, c in enumerate(case["costs"])]
    tables = {"before_event_day": [DEFAULT_HEADER] + rows + [["Total", "0", "", "0"]]}
    result = budget_check(case["budget"], tables)
    for key, value in case["expect"].items():
        assert result[key] == value, result


def test_edit_does_not_mutate_input():
    original = [list(DEFAULT_HEADER), ["A", "1", "", "1tr"], ["Total", "0", "", "0"]]
    snapshot = [list(r) for r in original]
    apply_updates({"before_event_day": original},
                  [{"operation": "delete", "table": "before_event_day", "row_index": 1, "new_values": []}])
    assert original == snapshot


def test_update_keeps_blank_cells():
    table = [list(DEFAULT_HEADER), ["A", "2", "1 week before", "1tr"], ["Total", "0", "", "0"]]
    tables, problems = apply_updates({"on_event_day": table},
                                     [{"operation": "update", "table": "on_event_day", "row_index": -1,
                                       "new_values": ["A", "", "", "2tr"]}])
    assert not problems
    assert tables["on_event_day"][1] == ["A", "2", "1 week before", "2tr"]
    assert tables["on_event_day"][-1][3] == "2000000"


TODAY = date(2026, 12, 2)


@pytest.mark.parametrize("case", cases("date"))
def test_date(case):
    got = parse_event_dates(case["input"], TODAY)
    assert [[c["solar"], c["read_as"]] for c in got["candidates"]] == case["expect"], got
    if "problems" in case:
        assert len(got["problems"]) == case["problems"], got["problems"]


@pytest.mark.parametrize("case", cases("offset"))
def test_offset(case):
    assert parse_relative_offset(case["input"]) == case["expect"]
