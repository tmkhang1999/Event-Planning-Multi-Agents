"""Grounding: names, titles, descriptions, dates and spoken amounts found in a chat message by code.

Own small Vietnamese fixture (a company trip), separate from the realistic eval datasets, so these tests do
not encode answers of the eval sets.
"""
import datetime as dt
import sqlite3

import pytest
from sqlalchemy import create_engine, event

from conftest import import_graph_module
from fake_planz import SCHEMA, MySQLOnSQLite, _register

gr = import_graph_module("modules.services.graphs.event_database.grounding")

TODAY = dt.date(2026, 12, 3)  # a Thursday
SEED = """
INSERT INTO planz_projects VALUES (1, 'Du lich cong ty 2027', '', '2026-10-01', '2027-03-01 00:00:00', 0);
INSERT INTO planz_users VALUES (1, 'Linh', 'Tr\u1ea7n Th\u1ecb'), (2, 'Linh', 'V\u00f5 Ng\u1ecdc'),
  (3, 'Tu\u1ea5n', 'Ph\u1ea1m'), (4, 'Mai', '\u0110\u1ed7 Thanh'), (5, 'H\u00e0', 'Nguy\u1ec5n'), (6, 'Minh', 'L\u00ea');
INSERT INTO planz_roles VALUES (1, 'K\u1ebf to\u00e1n'), (2, '\u0110i\u1ec1u ph\u1ed1i');
INSERT INTO planz_roles_in_project VALUES (1, 1), (2, 2);
INSERT INTO planz_milestones VALUES (1, 1, 'Kh\u1edfi h\u00e0nh', '2027-02-20', 0);
INSERT INTO planz_budgets VALUES (1, 1, 'Xe v\u00e0 v\u00e9', 90000000), (2, 1, 'Kh\u00e1ch s\u1ea1n', 120000000);
INSERT INTO planz_expenses VALUES (1, 1, 1, 'C\u1ecdc xe 45 ch\u1ed7', 15000000, '2026-11-20'),
  (2, 1, 2, 'C\u1ecdc kh\u00e1ch s\u1ea1n \u0111\u1ee3t 1', 2500000, '2026-11-25'),
  (3, 1, 0, 'C\u00e0 ph\u00ea h\u1ecdp nh\u00e0 xe', 480000, '2026-11-26');
INSERT INTO planz_tasks VALUES
  (1, 1, 'Th\u1eed v\u00e1y \u0111\u1ed3ng ph\u1ee5c', NULL, '2026-12-10', 4, NULL, 1, NULL, 0, 1, 1, 2, 0, '2026-11-01'),
  (2, 1, '\u0110\u1eb7t kh\u00e1ch s\u1ea1n', 'Gi\u1eef 20 ph\u00f2ng \u0111\u00f4i, nh\u1eadn ph\u00f2ng 14:00 ng\u00e0y 20/02.', '2026-12-01', 1,
   '2', 2, NULL, 0, 1, 1, 3, 2, '2026-11-01'),
  (3, 1, 'Thu\u00ea xe \u0111\u01b0a \u0111\u00f3n', NULL, '2026-12-05', 3, NULL, 1, NULL, 0, 1, 1, 2, 1, '2026-11-02'),
  (4, 1, 'In s\u1ed5 tay h\u00e0nh tr\u00ecnh', NULL, '2026-12-20', 6, NULL, 1, NULL, 1, 1, 1, 1, 0, '2026-11-03');
"""


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    path = tmp_path_factory.mktemp("gr") / "g.sqlite"
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA + SEED)
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    event.listen(engine, "connect", lambda c, _: _register(c))
    return gr.build_index(MySQLOnSQLite(engine), 1)


def g(index, text, asker=None):
    return gr.ground(text, index, TODAY, asker)


def said_people(res):
    return {h.said: sorted(p.name for p in h.candidates) for h in res.people}


def titles(res):
    return [h.row.title for h in res.items]


# ---------- people

def test_shared_first_name_lists_both(index):
    assert said_people(g(index, "Linh c\u00f2n vi\u1ec7c g\u00ec ch\u01b0a xong")) == {
        "Linh": ["Linh Tr\u1ea7n Th\u1ecb", "Linh V\u00f5 Ng\u1ecdc"]}


def test_last_name_after_first_narrows(index):
    assert said_people(g(index, "linh vo xong chua")) == {"linh vo": ["Linh V\u00f5 Ng\u1ecdc"]}


def test_role_word_right_after_a_shared_name_says_who(index):
    both = ["Linh Tr\u1ea7n Th\u1ecb", "Linh V\u00f5 Ng\u1ecdc"]
    res = g(index, "Linh k\u1ebf to\u00e1n c\u00f2n vi\u1ec7c g\u00ec")
    assert said_people(res) == {"Linh k\u1ebf to\u00e1n": ["Linh Tr\u1ea7n Th\u1ecb"]}
    assert res.people[0].how == "role" and res.likely() == ["Linh Tr\u1ea7n Th\u1ecb"] and not res.shared_names()
    assert said_people(g(index, "linh ben ke toan nhe, xong chua")) == {"linh ben ke toan": ["Linh Tr\u1ea7n Th\u1ecb"]}
    # a title word alone is also a verb ("has Linh coordinated ..."), and words further on are about something else
    assert said_people(g(index, "Linh \u0111i\u1ec1u ph\u1ed1i xong ch\u01b0a")) == {"Linh": both}
    assert said_people(g(index, "Linh c\u00f2n vi\u1ec7c g\u00ec v\u1ec1 k\u1ebf to\u00e1n")) == {"Linh": both}


def test_week_is_not_tuan(index):
    res = g(index, "tu\u1ea7n sau c\u00f3 vi\u1ec7c g\u00ec")
    assert res.people == []
    assert [(d.start, d.end) for d in res.dates] == [("2026-12-07", "2026-12-13")]


def test_tuan_with_accents_or_address_is_the_person(index):
    assert said_people(g(index, "Tu\u1ea5n xong vi\u1ec7c xe ch\u01b0a")) == {"Tu\u1ea5n": ["Tu\u1ea5n Ph\u1ea1m"]}
    assert said_people(g(index, "a tuan xong chua")) == {"tuan": ["Tu\u1ea5n Ph\u1ea1m"]}


def test_tomorrow_is_not_mai(index):
    res = g(index, "mai co viec gi den han")
    assert res.people == []


def test_plain_minh_is_me_but_capital_minh_is_a_name(index):
    assert g(index, "vest cua minh het bao nhieu").people == []
    assert said_people(g(index, "viec cua Minh")) == {"Minh": ["Minh L\u00ea"]}


def test_place_name_is_not_a_person(index):
    assert g(index, "Mai H\u00e0 N\u1ed9i c\u00f3 m\u01b0a kh\u00f4ng").people == []


# ---------- titles and descriptions

def test_accented_word_is_not_dropped_as_its_plain_particle(index):
    # dress (vay, rising tone) and the particle (vay, heavy tone) are both "vay" without accents
    assert titles(g(index, "th\u1eed v\u00e1y h\u00f4m n\u00e0o v\u1eady"))[0] == "Th\u1eed v\u00e1y \u0111\u1ed3ng ph\u1ee5c"


def test_task_and_expense_with_the_same_words_are_both_shown_and_noted(index):
    res = g(index, "kh\u00e1ch s\u1ea1n sao r\u1ed3i")
    kinds = {h.row.kind for h in res.items}
    assert {"task", "expense"} <= kinds
    assert any("both a task and an expense" in n for n in res.notes)


def test_fact_in_a_description_is_found_with_a_snippet(index):
    res = g(index, "m\u1ea5y gi\u1edd \u0111\u01b0\u1ee3c nh\u1eadn ph\u00f2ng")
    hit = next(h for h in res.items if h.row.title == "\u0110\u1eb7t kh\u00e1ch s\u1ea1n")
    assert "14:00" in hit.snippet or hit.where == "title"


def test_deleted_task_is_marked(index):
    res = g(index, "so tay hanh trinh con khong")
    assert res.items and res.items[0].row.kind == "deleted_task"
    assert "DELETED" in res.to_prompt()


def test_word_without_accent_in_an_accented_message_is_not_its_accented_twin(index):
    # "so" (compare) typed in a message with accents is not "s\u1ed5" (notebook) of the deleted task's title
    res = g(index, "So v\u1edbi n\u0103m ngo\u00e1i th\u00ec h\u00e0nh l\u00fd nhi\u1ec1u h\u01a1n kh\u00f4ng")
    assert all("so" not in h.matched for h in res.items)


def test_one_shared_word_is_shown_as_a_weak_match():
    row = gr.Row("task", 3, "Thue xe dua don", {"status": "open", "deadline": "2026-12-05", "assignee": "Mai"},
                 toks=["thue", "xe", "dua", "don"])
    one = gr.ItemHit(row, 3.2, ["thue"], "title")
    assert one.weak() and not gr.ItemHit(row, 5.0, ["thue", "xe"], "title").weak()
    assert not gr.ItemHit(row, 3.2, ["thue"], "description").weak()
    # a two-word title named by one of its words is half the title, not a chance match
    assert not gr.ItemHit(gr.Row("task", 9, "May vest", toks=["may", "vest"]), 3.2, ["vest"], "title").weak()
    assert "only the word 'thue' matches" in gr.Grounding(items=[one]).to_prompt()


def test_one_letter_is_never_a_title_word(index):
    assert g(index, "hi b").items == [] and g(index, "c oi").items == []


def test_small_talk_has_no_content():
    for text in ("hi b", "???", "da vangg", "ok thanks a", "D\u1ea1 v\u00e2ng \u1ea1", "", "hic", "troi oi"):
        assert gr.no_content(text), text
    for text in ("ai lam?", "con cua Minh?", "2", "xong chua", "anything else?"):
        assert not gr.no_content(text), text


def test_amount_two_expenses_share_is_settled_by_the_earlier_turn(index):
    msg = "15tr la coc hay tra het"
    res = gr.ground(msg, index, TODAY, None, "xe dua don dat chua")
    hit = res.amounts[0]
    assert len(hit.expenses) == 1 and res.likely() == []  # one candidate: nothing to settle
    hit.expenses.append(gr.Row("expense", 99, "Coc may chieu", {"amount": 15000000, "date": "2026-11-27",
                                                                 "category": ""}, toks=["coc", "may", "chieu"]))
    gr._settle_by_context(res, msg, "xe dua don dat chua")
    assert res.likely() == [hit.expenses[0].title] and "most likely that one" in res.to_prompt()
    # words of the message itself settle nothing ("coc" is in both titles), nor does an unrelated turn
    for context in ("coc bao nhieu", "khach san the nao", ""):
        hit.likely = None
        gr._settle_by_context(res, msg, context)
        assert res.likely() == [], context


def test_shared_first_name_is_settled_by_the_person_shown_before(index):
    res = gr.ground("Linh con viec gi", index, TODAY, None, "Ai lo khach san Linh V\u00f5 Ng\u1ecdc")
    assert res.likely() == ["Linh V\u00f5 Ng\u1ecdc"]
    assert gr.ground("Linh con viec gi", index, TODAY).likely() == []


def test_a_word_only_one_title_has_names_it():
    row = gr.Row("task", 3, "May vest chu re", {"status": "done", "deadline": "2026-10-30", "assignee": "Khang"},
                 toks=["may", "vest", "chu", "re"])
    assert gr.ItemHit(row, 3.2, ["vest"], "title").weak()
    assert not gr.ItemHit(row, 3.2, ["vest"], "title", unique=True).weak()


def test_unique_word_is_found_from_the_titles(index):
    hit = next(h for h in g(index, "khoi the nao").items if h.row.kind == "milestone")
    assert hit.matched == ["khoi"] and hit.unique
    # two matched words are not "one unique word", whatever the titles hold
    assert not any(h.unique for h in g(index, "dat khach san chua").items if len(set(h.matched)) > 1)


def test_task_or_expense_is_read_from_money_words(index):
    assert "expense is meant" in g(index, "kh\u00e1ch s\u1ea1n c\u1ecdc h\u1ebft bao nhi\u00eau ti\u1ec1n").to_prompt()
    assert "task is meant" in g(index, "kh\u00e1ch s\u1ea1n \u0111\u1eb7t xong ch\u01b0a").to_prompt()


def test_small_talk_points_to_nothing(index):
    assert g(index, "ok thanks").items == [] and g(index, "da vang a").to_prompt() == ""


# ---------- dates

@pytest.mark.parametrize("text,start,end", [
    ("th\u1ee9 6 n\u00e0y", "2026-12-04", "2026-12-04"),
    ("t6 tuan sau", "2026-12-11", "2026-12-11"),
    ("chu nhat", "2026-12-06", "2026-12-06"),
    ("thang truoc", "2026-11-01", "2026-11-30"),
    ("t10", "2026-10-01", "2026-10-31"),
    ("thang 1", "2027-01-01", "2027-01-31"),
    ("ngay 10", "2026-12-10", "2026-12-10"),
    ("next week", "2026-12-07", "2026-12-13"),
])
def test_relative_dates(index, text, start, end):
    res = g(index, f"viec {text} la gi")
    assert any((d.start, d.end) == (start, end) for d in res.dates), [(d.said, d.start, d.end) for d in res.dates]


def test_day_month_without_year_is_the_nearest_one(index):
    res = g(index, "cac viec xong tu 1/11 den 30/11")
    assert {d.start for d in res.dates} >= {"2026-11-01", "2026-11-30"}


def test_lunar_date_and_tet(index):
    res = g(index, "truoc 23 thang chap va truoc tet")
    starts = {d.start for d in res.dates}
    assert "2027-01-30" in starts and "2027-02-06" in starts


# ---------- amounts

@pytest.mark.parametrize("text,value", [
    ("2 c\u1ee7 r\u01b0\u1ee1i", 2_500_000), ("5 l\u00edt", 500_000), ("3 tri\u1ec7u 2", 3_200_000), ("15tr", 15_000_000),
])
def test_spoken_amounts(index, text, value):
    res = g(index, f"khoan {text} la gi")
    assert res.amounts and res.amounts[0].value == value


def test_amount_points_to_the_expense(index):
    res = g(index, "kho\u1ea3n g\u1ea7n 5 l\u00edt h\u00f4m n\u00e0o")
    assert [e.title for e in res.amounts[0].expenses] == ["C\u00e0 ph\u00ea h\u1ecdp nh\u00e0 xe"]


def test_threshold_is_a_filter_not_a_payment(index):
    res = g(index, "khoan chi tren 10 trieu")
    assert res.amounts[0].threshold and res.amounts[0].expenses == []


def test_nothing_found_gives_an_empty_prompt(index):
    assert g(index, "ok cam on nhe").to_prompt() == ""


# ---------- search for one item (lookup)

def _rank_by(order):
    """A stand-in for semantic.MeaningIndex.rank: titles in the given order per text, best first."""
    def rank(rows, text, k):
        by = {r.title: r for r in rows}
        return [(by[t], 1.0 - i / 10) for i, t in enumerate(order.get(text, [])) if t in by][:k]
    return rank


def test_search_puts_the_named_item_first_and_adds_rows_close_in_meaning(index):
    hotel, bus = "\u0110\u1eb7t kh\u00e1ch s\u1ea1n", "Thu\u00ea xe \u0111\u01b0a \u0111\u00f3n"
    rank = _rank_by({"khach san giu may phong": [bus, hotel]})
    found = [r.title for r in gr.search_items("khach san giu may phong", index, rank)]
    assert found[0] == hotel and bus in found   # the word match leads; the row found by meaning follows


def test_search_without_meaning_still_finds_by_words(index):
    found = gr.search_items("khach san giu may phong", index, None)
    assert found and found[0].title == "\u0110\u1eb7t kh\u00e1ch s\u1ea1n"


def test_search_adds_the_item_the_previous_answer_showed(index):
    """A follow-up names nothing ("who does that?"): the item shown before is a candidate."""
    bus = "Thu\u00ea xe \u0111\u01b0a \u0111\u00f3n"
    assert [r.title for r in gr.search_items("ai lam cai nay", index, None, shown=[bus])] == [bus]
    assert gr.search_items("ai lam cai nay", index, None) == []


def test_search_reads_every_wording_and_the_closest_one_decides(index):
    """The raw message names nothing; the action step's naming of the thing finds it."""
    dress, hotel = "Th\u1eed v\u00e1y \u0111\u1ed3ng ph\u1ee5c", "\u0110\u1eb7t kh\u00e1ch s\u1ea1n"
    rank = _rank_by({"cai do xong chua": [hotel], "uniform fitting": [dress]})
    found = [r.title for r in gr.search_items(["cai do xong chua", "uniform fitting", ""], index, rank)]
    assert set(found) == {dress, hotel}


def test_search_survives_a_failing_meaning_lookup(index):
    def broken(rows, text, k):
        raise RuntimeError("embedder down")
    found = gr.search_items("khach san giu may phong", index, broken)
    assert found and found[0].title == "\u0110\u1eb7t kh\u00e1ch s\u1ea1n"


def test_search_finds_other_kinds_than_tasks(index):
    found = gr.search_items("coc xe 45 cho bao nhieu", index, None)
    assert ("expense", "C\u1ecdc xe 45 ch\u1ed7") in {(r.kind, r.title) for r in found}


def test_roles_of_another_project_are_not_put_on_people(tmp_path):
    from fake_planz import PROJECT, make_fake_db
    path = tmp_path / "g.sqlite"
    db = make_fake_db(path)
    con = sqlite3.connect(str(path))
    con.executescript("""DROP TABLE planz_roles_in_project;
        CREATE TABLE planz_roles_in_project (user_id INTEGER, role_id INTEGER, project_id INTEGER);
        INSERT INTO planz_roles VALUES (3, 'Party host');
        INSERT INTO planz_roles_in_project VALUES (2, 3, 8), (1, 1, 7);""")
    con.commit()
    con.close()
    roles = {p.name: p.role for p in gr.build_index(db, PROJECT).people}
    assert roles["Lan Anh Nguyen"] == "Bride" and not roles["Minh Tran"]


def test_a_message_that_names_no_topic_is_vague():
    for text in ["sao r a", "c\u00f3 g\u00ec m\u1edbi ko", "any news?", "check gi\u00fap em v\u1edbi", "hi, any updates?",
                 "c\u00f2n g\u00ec ko \u1ea1", "what's new"]:
        assert gr.vague(text), text
    # Small talk, or one word about the event, and it is not vague.
    for text in ["hi", "ok thanks", "", "t\u00ecnh h\u00ecnh chung sao r", "task sao r", "ng\u00e2n s\u00e1ch sao r",
                 "em c\u1ea7n l\u00e0m g\u00ec", "how is the event going", "deadline?"]:
        assert not gr.vague(text), text
