"""checks.py: spec findings against the grounding, and numbers computed in code.

Uses the company-trip fixture of test_grounding.py (not an eval set).
"""
import datetime as dt
from decimal import Decimal

from conftest import import_graph_module
from test_grounding import g, index  # noqa: F401  (index is a pytest fixture)

ck = import_graph_module("modules.services.graphs.event_database.checks")
qb = import_graph_module("modules.services.graphs.event_database.query_builder")


def spec(**kw):
    return qb.QuerySpec(**kw)


def task_rows(*titles):
    return {"rows": [{"title": t} for t in titles], "note": None}


# ---------- the choice of action

def test_small_talk_is_not_a_data_question(index):
    assert "reply" in ck.decision_findings("clarify", "da vangg", g(index, "da vangg"), {"action": "query"})
    assert "reply" in ck.decision_findings("query", "???", g(index, "???"), {})
    assert ck.decision_findings("reply", "hi b", g(index, "hi b"), {}) is None
    # after a question back, "da vang" answers that question
    assert ck.decision_findings("query", "da vang", g(index, "da vang"), {"action": "clarify"}) is None


def test_fixed_small_talk_line_is_in_the_users_language():
    assert "ch\u1ec9 xem" in ck.small_talk_reply("vi") and "read only" in ck.small_talk_reply("en")
    assert "read only" in ck.small_talk_reply(None)


def test_follow_up_that_names_nothing_continues_the_previous_turn(index):
    last = {"action": "query", "spec": {"subject": "tasks"}}
    assert "follow-up" in ck.decision_findings("clarify", "con gi nua khong", g(index, "con gi nua khong"), last)
    # nothing to continue, a question already asked, or a message that names something: the question stands
    assert ck.decision_findings("clarify", "con gi nua khong", g(index, "con gi nua khong"), {}) is None
    assert ck.decision_findings("clarify", "con gi nua khong", g(index, "con gi nua khong"),
                                {**last, "action": "clarify"}) is None
    named = "\u0111\u1eb7t kh\u00e1ch s\u1ea1n th\u00ec sao"
    assert ck.decision_findings("clarify", named, g(index, named), last) is None


def test_amount_that_few_expenses_share_is_listed_not_asked(index):
    gr = import_graph_module("modules.services.graphs.event_database.grounding")
    msg = "15tr la coc hay tra het"
    res = g(index, msg)
    res.amounts[0].expenses.append(gr.Row("expense", 99, "Coc may chieu", {"amount": 15000000, "date": "2026-11-27",
                                                                           "category": ""}, toks=["coc", "may", "chieu"]))
    found = ck.decision_findings("clarify", msg, res, {})
    assert "Coc may chieu" in found and "min_amount = max_amount = 15000000" in found
    assert ck.decision_findings("query", msg, res, {}) is None


def test_reading_line_is_short_and_in_the_users_language():
    assert ck.assumption_line("vi", "C\u00e1c vi\u1ec7c c\u1ee7a Lan?") == "M\u00ecnh hi\u1ec3u c\u00e2u n\u00e0y l\u00e0: C\u00e1c vi\u1ec7c c\u1ee7a Lan."
    assert ck.assumption_line("en", "Lan's tasks") == "I read this as: Lan's tasks."
    assert ck.assumption_line("vi", "  ") == ""


def test_question_back_the_earlier_turn_settles(index):
    gr = import_graph_module("modules.services.graphs.event_database.grounding")
    msg = "Linh con viec gi"
    settled = gr.ground(msg, index, dt.date(2026, 12, 3), None, "Linh V\u00f5 Ng\u1ecdc lo khach san")
    assert "Linh V\u00f5 Ng\u1ecdc" in ck.decision_findings("clarify", msg, settled, {"action": "query"})
    assert ck.decision_findings("query", msg, settled, {"action": "query"}) is None
    assert ck.decision_findings("clarify", msg, g(index, msg), {"action": "query"}) is None


def test_shared_name_goes_to_the_item_only_when_the_message_says_its_title(index):
    said = "Linh lo \u0111\u1eb7t kh\u00e1ch s\u1ea1n ch\u01b0a"
    line = ck.decision_findings("clarify", said, g(index, said), {})
    assert "use lookup" in line and "\u0110\u1eb7t kh\u00e1ch s\u1ea1n" in line
    # one word of a title is not the title: the question back stands
    loose = "Linh c\u00f2n vi\u1ec7c g\u00ec v\u1ec1 xe"
    assert ck.decision_findings("clarify", loose, g(index, loose), {}) is None


# ---------- the coverage table: words that mean one spec field

def test_every_spec_field_is_in_the_coverage_table_or_listed_as_having_no_fixed_words():
    cued = {field for field, *_ in ck.FIELD_CUES}
    assert not cued & ck.NO_CUE
    assert cued | ck.NO_CUE == set(qb.QuerySpec.model_fields)


def fields(message, **kw):
    return [f for f, _ in ck.cue_findings(spec(subject="tasks", **kw), message)]


def test_cue_with_the_field_left_out_is_a_finding():
    assert fields("tu\u1ea7n sau c\u00f2n task n\u00e0o ch\u01b0a assign ko") == ["missing"]
    assert fields("any tasks with no owner yet?") == ["missing"]
    assert fields("vi\u1ec7c n\u00e0o m\u00e0 ko ph\u1ea3i t\u00f4i ph\u1ee5 tr\u00e1ch ch\u00ednh") == ["person_part"]
    assert fields("cai nao co toi phoi hop cung") == ["person"]
    assert fields("which ones are overdue") == ["status"]
    assert fields("m\u1ea5y vi\u1ec7c \u01b0u ti\u00ean cao") == ["priority"]
    assert fields("kho\u1ea3n n\u00e0o chi nhi\u1ec1u nh\u1ea5t") == ["order"]
    assert fields("t\u1ed5ng ti\u1ec1n nh\u00e0 h\u00e0ng, b\u1ecf ti\u1ec1n c\u1ecdc after party ra nh\u00e9") == ["unsupported"]


def test_cue_already_in_the_spec_is_fine():
    assert fields("task nao chua assign", missing="assignee") == []
    assert fields("viec khong phai toi phu trach", person="An", person_part="not_assignee") == []
    assert fields("cai kiem tra am chen co ai ho tro khong", text="am chen") == []
    assert fields("viec uu tien cao ma ko co ai ho tro", priority="high", missing="collaborators") == []
    assert fields("which ones are overdue", status="overdue") == []
    assert fields("khoan nao chi nhieu nhat", order="largest", limit=1) == []
    assert fields("ai nhieu viec nhat", measure="count", group_by="person") == []
    assert fields("tong tien tru coc ra", unsupported="exclude the deposit") == []
    assert fields("Linh c\u00f2n vi\u1ec7c g\u00ec", person="Linh") == []


# ---------- money asked, tasks listed

def test_money_question_answered_from_tasks_is_flagged(index):
    msg = "c\u00e0 ph\u00ea h\u1ecdp nh\u00e0 xe h\u1ebft bao nhi\u00eau ti\u1ec1n"
    found = ck.spec_findings(spec(subject="tasks", text="ca phe"), task_rows("Thu\u00ea xe \u0111\u01b0a \u0111\u00f3n"), g(index, msg), msg)
    assert any("C\u00e0 ph\u00ea h\u1ecdp nh\u00e0 xe" in f and "expenses" in f for f in found)


def test_counting_tasks_is_not_a_money_question(index):
    assert not ck.asks_money("bao nhieu viec chua xong")
    assert ck.asks_money("vest het may tien")
    assert ck.asks_money("how much did the bus deposit cost")


def test_expense_spec_for_money_question_is_fine(index):
    msg = "c\u00e0 ph\u00ea h\u1ecdp nh\u00e0 xe h\u1ebft bao nhi\u00eau ti\u1ec1n"
    res = {"rows": [{"title": "C\u00e0 ph\u00ea h\u1ecdp nh\u00e0 xe", "amount": 480000}], "note": None}
    assert ck.spec_findings(spec(subject="expenses", text="ca phe"), res, g(index, msg), msg) == []


# ---------- dates

def test_time_in_message_but_no_date_filter(index):
    msg = "tu\u1ea7n sau c\u00f3 vi\u1ec7c g\u00ec \u0111\u1ebfn h\u1ea1n"
    found = ck.spec_findings(spec(subject="tasks"), task_rows("Th\u1eed v\u00e1y \u0111\u1ed3ng ph\u1ee5c"), g(index, msg), msg)
    assert any("2026-12-07" in f and "no date_from" in f for f in found)


def test_dates_far_from_the_said_time(index):
    msg = "tu\u1ea7n sau c\u00f3 vi\u1ec7c g\u00ec \u0111\u1ebfn h\u1ea1n"
    s = spec(subject="tasks", date_from="2026-11-01", date_to="2026-11-30")
    assert any("do not meet" in f for f in ck.spec_findings(s, task_rows("x"), g(index, msg), msg))


def test_matching_dates_and_overdue_are_fine(index):
    msg = "tu\u1ea7n sau c\u00f3 vi\u1ec7c g\u00ec \u0111\u1ebfn h\u1ea1n"
    s = spec(subject="tasks", date_from="2026-12-07", date_to="2026-12-13")
    assert ck.spec_findings(s, task_rows("Th\u1eed v\u00e1y \u0111\u1ed3ng ph\u1ee5c"), g(index, msg), msg) == []
    msg2 = "vi\u1ec7c n\u00e0o qu\u00e1 h\u1ea1n t\u1eeb tu\u1ea7n tr\u01b0\u1edbc"
    assert ck.spec_findings(spec(subject="tasks", status="overdue"), task_rows("\u0110\u1eb7t kh\u00e1ch s\u1ea1n"),
                            g(index, msg2), msg2) == []


# ---------- named item missing

def test_named_item_missing_from_result(index):
    msg = "th\u1eed v\u00e1y xong ch\u01b0a"
    found = ck.spec_findings(spec(subject="tasks", text="thu"), task_rows("Thu\u00ea xe \u0111\u01b0a \u0111\u00f3n"), g(index, msg), msg)
    assert any("Th\u1eed v\u00e1y \u0111\u1ed3ng ph\u1ee5c" in f for f in found)


def test_one_word_match_is_not_a_named_item():
    gr = import_graph_module("modules.services.graphs.event_database.grounding")
    info = {"status": "open", "deadline": "2026-12-05", "assignee": "Mai"}
    row = gr.Row("task", 3, "Thue xe dua don", info, toks=["thue", "xe", "dua", "don"])
    rows = task_rows("Dat khach san")
    weak = gr.Grounding(items=[gr.ItemHit(row, 3.2, ["thue"], "title")])
    assert not ck.spec_findings(spec(subject="tasks"), rows, weak, "thue them nguoi duoc khong")
    named = gr.Grounding(items=[gr.ItemHit(row, 6.0, ["thue", "xe"], "title")])
    assert any("Thue xe dua don" in f for f in ck.spec_findings(spec(subject="tasks"), rows, named, "thue xe xong chua"))


def test_no_findings_without_grounding_or_for_small_talk(index):
    assert ck.spec_findings(spec(subject="tasks"), task_rows("x"), None, "x") == []
    assert ck.spec_findings(spec(subject="none"), {"rows": []}, g(index, "c\u1ea3m \u01a1n"), "c\u1ea3m \u01a1n") == []


# ---------- numbers computed in code

def test_computed_facts_sum_money_and_count_columns_only():
    rows = [{"id": 1, "title": "a", "amount": Decimal("1500000"), "year": 2026},
            {"id": 2, "title": "b", "amount": 2500000.5, "year": 2026}]
    f = ck.computed_facts(rows)
    assert f == {"rows": 2, "sum of amount": 4000000.5}


def test_computed_facts_skip_mixed_or_tiny_results():
    assert ck.computed_facts([]) == {}
    assert ck.computed_facts([{"amount": 5}]) == {"rows": 1}
    assert "sum of amount" not in ck.computed_facts([{"amount": 5}, {"amount": "n/a"}])
    assert ck.computed_facts([("a", 1), ("b", 2)]) == {}


def test_question_back_after_an_answer_about_one_item_is_read_as_a_follow_up(index):
    """A lookup turn saves no spec; the item it answered from is what a nameless follow-up continues."""
    last = {"action": "lookup", "spec": None, "shown": ["Thu\u00ea xe \u0111\u01b0a \u0111\u00f3n"]}
    line = ck.decision_findings("clarify", "ai lam vay", g(index, "ai lam vay"), last)
    assert "lookup" in line and "Thu\u00ea xe" in line
    assert ck.decision_findings("lookup", "ai lam vay", g(index, "ai lam vay"), last) is None
