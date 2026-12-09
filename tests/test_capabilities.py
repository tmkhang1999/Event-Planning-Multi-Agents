"""Capabilities: the stored table matches the SQL the chat really runs, and the fixed replies are well formed."""
import json
import logging
import re
from pathlib import Path

import pytest

from conftest import import_graph_module
from fake_planz import ME, PROJECT, make_fake_db

caps = import_graph_module("modules.services.graphs.event_database.capabilities")
qb = import_graph_module("modules.services.graphs.event_database.query_builder")

REALISTIC = Path(__file__).resolve().parents[1] / "evals"


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    return make_fake_db(tmp_path_factory.mktemp("caps") / "planz.sqlite")


@pytest.fixture(scope="module")
def subject_sql(db):
    """Every SQL text query_builder writes for a subject: a list, a count, and the variants that read more."""
    values = qb.project_values(db, PROJECT)
    specs = {
        "tasks": [{}, {"measure": "count"}, {"date_field": "created", "date_from": "2026-10-01"},
                  {"status": "deleted"}, {"missing": "collaborators"}, {"person": "me"}, {"status": "done_late"},
                  {"measure": "count", "group_by": "milestone"}, {"measure": "count", "group_by": "category"}],
        "expenses": [{}, {"measure": "total", "group_by": "category"}, {"measure": "total", "group_by": "month"}],
        "budgets": [{}, {"measure": "total"}, {"over_budget": True}],
        "milestones": [{}],
        "people": [{}, {"role": "Planner"}],
        "event": [{}],
    }
    out = {}
    for subject, variants in specs.items():
        texts = []
        for extra in variants:
            built = qb.build(qb.QuerySpec(subject=subject, **extra), values, project_id=PROJECT, user_id=ME,
                             workspace_link="L/")
            texts += [built["sql"], built.get("count_sql") or ""]
        out[subject] = " ".join(texts)
    return out


COLUMNS = [(row["subject"], name, column) for row in caps.STORED for name, column in row["columns"]]


@pytest.mark.parametrize("subject,name,column", COLUMNS, ids=[c for _, _, c in COLUMNS])
def test_every_stored_column_is_read_by_the_query_builder(subject_sql, subject, name, column):
    table, field = column.split(".")
    sql = subject_sql[subject]
    assert table in sql, f"{subject}: no query reads {table}"
    assert re.search(rf"\b{field}\b", sql), f"'{name}' ({column}) is listed as stored but no {subject} query reads it"


@pytest.mark.parametrize("subject,name,column", COLUMNS, ids=[c for _, _, c in COLUMNS])
def test_every_stored_column_exists_in_the_schema(db, subject, name, column):
    table, field = column.split(".")
    list(db._execute(f"SELECT {field} FROM {table} LIMIT 1"))  # raises on a column the schema does not have


def test_stored_covers_every_subject_of_the_query_spec():
    subjects = set(qb.QuerySpec.model_fields["subject"].annotation.__args__) - {"none"}
    assert {row["subject"] for row in caps.STORED} == subjects


@pytest.mark.parametrize("table", [caps.NOT_STORED, caps.CANNOT_DO], ids=["not_stored", "cannot_do"])
def test_tables_are_complete(table):
    keys = [row["key"] for row in table]
    assert len(keys) == len(set(keys))
    for row in table:
        assert row["en"] and row["vi"] and row["instead"]["en"] and row["instead"]["vi"], row["key"]
        assert all(cue == " ".join(re.findall(r"[a-z0-9]+", cue)) for cue in row["cues"]), row["key"]
    assert table[-1]["cues"] == ()  # the catch-all row is last and is never matched by a word


def test_prompt_block_names_everything():
    text = caps.to_prompt()
    assert text.isascii() and len(text) < 2500
    for row in caps.STORED:
        assert row["label"] in text
        assert all(name in text for name, _ in row["columns"])
    assert all(row["en"] in text for row in caps.NOT_STORED + caps.CANNOT_DO)
    assert "read only" in text and "never guess or invent" in text
    assert "description" in text  # notes are stored: the model must look there before refusing


def sentences(reply: str) -> int:
    return len(re.findall(r"[.?!](?:\s|$)", re.sub(r"</?p>", "", reply)))


@pytest.mark.parametrize("kind", caps.KINDS)
@pytest.mark.parametrize("lang", ["vi", "en"])
@pytest.mark.parametrize("about", ["", "c\u00e1i \u0111\u00f3"])
def test_reply_is_one_short_html_paragraph(kind, lang, about):
    text = caps.reply(kind, lang, about)
    assert text.startswith("<p>") and text.endswith("</p>") and text.count("<p>") == 1
    assert 1 <= sentences(text) <= 2, text
    assert len(text) < 320
    if not about:
        assert not re.search(r"\d", text)  # nothing that could pass for the event's data
        assert text.isascii() == (lang == "en")


def test_reply_in_vietnamese_or_english():
    assert "\u1ee8ng d\u1ee5ng kh\u00f4ng l\u01b0u" in caps.reply("not_stored", "vi")
    assert "does not store" in caps.reply("not_stored", "en", "contacts")
    assert "ch\u1ec9 xem \u0111\u01b0\u1ee3c" in caps.reply("decline_write", "vi")
    assert "only read" in caps.reply("decline_write", "en")
    # no language detected: English, as the rest of the chat does
    assert caps.reply("too_vague", None) == caps.reply("too_vague", "en")


def test_not_stored_names_the_topic_and_says_what_to_ask_instead():
    text = caps.reply("not_stored", "vi", "s\u1ed1 \u0111i\u1ec7n tho\u1ea1i c\u1ee7a anh H\u00f9ng")
    assert "s\u1ed1 \u0111i\u1ec7n tho\u1ea1i" in text and "ai ph\u1ee5 tr\u00e1ch" in text
    text = caps.reply("not_stored", "en", "the VAT invoice for the deposit")
    assert "invoices" in text and "expenses recorded" in text
    # a key works as well as the user's words
    assert caps.reply("not_stored", "en", "weather") == caps.reply("not_stored", "en", "will it rain on the 18th")


def test_unknown_topic_is_named_as_the_user_said_it():
    text = caps.reply("not_stored", "vi", "l\u1ecbch bay c\u1ee7a s\u1ebfp")
    assert "(l\u1ecbch bay c\u1ee7a s\u1ebfp)" in text and "c\u00f4ng vi\u1ec7c" in text
    text = caps.reply("decline_write", "en", "book a taxi")
    assert "(book a taxi)" in text and "can't do that" in text


def test_decline_write_offers_the_read_only_alternative():
    text = caps.reply("decline_write", "vi", "nh\u1eafc m\u1ea5y b\u1ea1n \u0111\u00f3 gi\u00fap anh")
    assert "nh\u1eafc nh\u1edf" in text and "ng\u01b0\u1eddi ph\u1ee5 tr\u00e1ch" in text
    text = caps.reply("decline_write", "en", "move the deadline to the 16th")
    assert "change tasks, deadlines" in text and "in the app" in text


def test_needs_item_and_too_vague_quote_the_users_word():
    assert '"c\u00e1i \u0111\u00f3"' in caps.reply("needs_item", "vi", "c\u00e1i \u0111\u00f3")
    assert '"that one"' in caps.reply("needs_item", "en", "that one?")
    assert "about the budget?" in caps.reply("too_vague", "en", "the budget")
    assert "vi\u1ec7c n\u00e0o \u0111ang qu\u00e1 h\u1ea1n" in caps.reply("too_vague", "vi")


def test_about_is_escaped_and_cut_short():
    text = caps.reply("not_stored", "en", "<script>alert(1)</script>")
    assert "<script>" not in text and "&lt;script&gt;" in text
    long = "the full minute by minute seating chart of every table " * 5
    text = caps.reply("needs_item", "en", long)
    assert "..." in text and len(text) < 320


def test_unknown_kind_is_an_error_and_unknown_language_is_logged(caplog):
    with pytest.raises(ValueError, match="not_stored, decline_write"):
        caps.reply("refuse", "en")
    with caplog.at_level(logging.WARNING):
        assert caps.reply("too_vague", "fr") == caps.reply("too_vague", "en")
    assert "using English" in caplog.text


@pytest.mark.parametrize("text,table,key", [
    ("co sdt 4 ng do ko", "NOT_STORED", "contacts"),
    ("B\u00ean M\u01b0\u1eddng Thanh xu\u1ea5t VAT cho kho\u1ea3n c\u1ecdc ch\u01b0a", "NOT_STORED", "invoices"),
    ("Cho c xin b\u1ea3n h\u1ee3p \u0111\u1ed3ng \u0111\u00e3 k\u00fd c\u1ee7a ByteHarbor nh\u00e9", "NOT_STORED", "files"),
    ("Mai H\u00e0 N\u1ed9i c\u00f3 m\u01b0a ko nh\u1ec9 c\u00f2n \u0111i ph\u00e1t thi\u1ec7p", "NOT_STORED", "weather"),
    ("Nh\u00e0 trai confirm \u0111\u01b0\u1ee3c bao nhi\u00eau kh\u00e1ch r\u1ed3i nh\u1ec9", "NOT_STORED", "guests"),
    ("Ti\u1ec1n b\u00ean t\u00e0i tr\u1ee3 chuy\u1ec3n v\u1ec1 t\u1edbi gi\u1edd \u0111\u01b0\u1ee3c bn r\u1ed3i", "NOT_STORED", "income"),
    ("nhac c Linh duyet bai do ho e nha", "CANNOT_DO", "remind"),
    ("gan vu bao ve cho Khoa di", "CANNOT_DO", "assign"),
    ("cai vu thu slide doi qua Nhi dc k", "CANNOT_DO", "assign"),
    # 'nhac' is also "remind": the cue that comes first in the text decides
    ("doi nguoi gom nhac sang Phuc luon di", "CANNOT_DO", "assign"),
    ("mark done c\u00e1i duy\u1ec7t backdrop gi\u00fap m\u00ecnh nha", "CANNOT_DO", "edit"),
    ("T\u1ea1o th\u00eam vi\u1ec7c thu\u00ea xe 16 ch\u1ed7 cho c nh\u00e9 h\u1ea1n m\u00f9ng 10", "CANNOT_DO", "create"),
    ("restore task \u0111\u1ea5y cho a th\u1eed", "CANNOT_DO", "delete"),
])
def test_topic_of_reads_how_people_type(text, table, key):
    assert caps.topic_of(text, getattr(caps, table))["key"] == key


def test_topic_of_finds_nothing_in_other_words():
    assert caps.topic_of("T\u1ed1i \u0111\u1ea5y qu\u00e1n m\u1edf \u0111\u1ebfn m\u1ea5y gi\u1edd") is None
    assert caps.topic_of("") is None and caps.topic_of(None) is None


def _labelled(intent):
    labels = json.loads((REALISTIC / "behaviour_labels.json").read_text(encoding="utf-8"))["labels"]
    rows = []
    for name in ("data/refs.json", "dev2/refs.json", "heldout/refs.json"):
        for m in json.loads((REALISTIC / name).read_text(encoding="utf-8")):
            if labels.get(m["id"], {}).get("intent") == intent:
                rows.append(pytest.param(m["text"], m.get("lang") or "vi", id=m["id"]))
    return rows


@pytest.mark.parametrize("kind,intent", [("not_stored", "not_stored"), ("decline_write", "write_request")])
def test_every_labelled_message_gets_a_wellformed_reply(kind, intent):
    """The realistic sets' not-stored and write messages, given whole as 'about': never an error, never long."""
    rows = _labelled(intent)
    assert len(rows) >= 15
    for row in rows:
        text, lang = row.values
        out = caps.reply(kind, "en" if lang == "en" else "vi", text)
        assert out.startswith("<p>") and out.endswith("</p>") and 1 <= sentences(out) <= 2, (row.id, out)


def test_source_is_ascii():
    assert Path(caps.__file__).read_bytes().isascii()
