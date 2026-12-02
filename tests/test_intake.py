"""Intake decided in code: which details are filled, missing or unreadable for this event type, and whether
the model's suggestion form kept what the user said.

Written before the code (test-first). The /try form contract stays the same; code adds an intake block.
"""
import json
from datetime import date

import pytest

from modules.services.intake import FORM_FIELDS, assess_intake, check_form, detect_template, parse_guest_count

TODAY = date(2026, 12, 2)


def _details(**kw):
    base = {f: None for f in FORM_FIELDS}
    base.update(kw)
    return base


@pytest.mark.parametrize("purpose,template", [
    ("dam cuoi cua con gai", "wedding_north"),
    ("Tiec cuoi o Ha Noi", "wedding_north"),
    ("tiec cuoi nam cong ty", "tat_nien"),  # the longer match wins over 'tiec cuoi'
    ("Tat nien phong ban", "tat_nien"),
    ("thoi noi be Na", "thoi_noi"),
    ("hop lop 10 nam", None),
    (None, None),
])
def test_detect_template(purpose, template):
    assert detect_template(purpose) == template


@pytest.mark.parametrize("text,count", [
    ("300", 300), ("300 khach", 300), ("khoang 250-300 nguoi", 300), ("50 guests", 50),
    ("30 mam", None), ("20 ban", None), ("dong", None), (None, None),
])
def test_parse_guest_count(text, count):
    assert parse_guest_count(text) == count


def test_nothing_known_asks_for_the_purpose_first():
    r = assess_intake(_details(), today=TODAY)
    assert r["ready"] is False and r["next_slot"] == "purpose" and r["template_id"] is None


def test_wedding_needs_date_guests_and_budget():
    r = assess_intake(_details(purpose="dam cuoi"), today=TODAY)
    assert r["template_id"] == "wedding_north"
    assert r["missing_required"] == ["deadline", "guests", "budget"] and r["next_slot"] == "deadline"


def test_ambiguous_date_is_not_filled():
    r = assess_intake(_details(purpose="dam cuoi", deadline="15/1", guests="300", budget="300tr"), today=TODAY)
    slot = r["slots"]["deadline"]
    assert slot["status"] == "ambiguous" and len(slot["options"]) == 2
    assert r["ready"] is False and r["next_slot"] == "deadline"


def test_unreadable_values_say_why():
    r = assess_intake(_details(purpose="dam cuoi", deadline="Tuan toi", guests="30 mam", budget="kha nhieu"),
                      today=TODAY)
    assert {k: r["slots"][k]["status"] for k in ("deadline", "guests", "budget")} == \
        {"deadline": "unreadable", "guests": "unreadable", "budget": "unreadable"}
    assert "mam" in r["slots"]["guests"]["note"] and r["slots"]["budget"]["note"]
    assert all(s["note"].isascii() for s in r["slots"].values() if s["note"])


def test_ready_wedding_lists_assumptions_and_parsed_values():
    r = assess_intake(_details(purpose="dam cuoi", deadline="18/4/2027", guests="250 khach", budget="300tr"),
                      today=TODAY)
    assert r["ready"] is True and r["missing_required"] == [] and r["next_slot"] is None
    assert r["slots"]["deadline"]["parsed"] == "2027-04-18" and r["slots"]["guests"]["parsed"] == 250
    assert r["slots"]["budget"]["parsed"] == [300_000_000, 300_000_000]
    assert any("mien Bac" in a for a in r["assumptions"])  # the template is northern customs
    assert r["budget_floor"]["status"] == "ok"


def test_budget_below_floor_is_a_warning_not_a_block():
    r = assess_intake(_details(purpose="dam cuoi", deadline="18/4/2027", guests="250", budget="100tr"),
                      today=TODAY)
    assert r["ready"] is True and r["budget_floor"]["status"] == "too_low"
    assert any("muc toi thieu" in w for w in r["warnings"])


def test_event_without_template_uses_generic_slots():
    r = assess_intake(_details(purpose="hop lop", deadline="18/4/2027", guests="40"), today=TODAY)
    assert r["template_id"] is None and r["ready"] is True  # budget is optional here
    assert any("ngan sach" in a for a in r["assumptions"])


def test_thoi_noi_budget_is_optional():
    r = assess_intake(_details(purpose="thoi noi", deadline="18/4/2027", guests="40"), today=TODAY)
    assert r["template_id"] == "thoi_noi" and r["ready"] is True


# ---------- the model's suggestion form ----------

def _form(**answers):
    questions = ["Muc dich?", "Bao nhieu khach?", "Ngan sach?", "Khi nao?", "Bao lau?", "O dau?", "Chu de?",
                 "Hoat dong?"]
    form = {"Command": "Ok"}
    for q, field in zip(questions, FORM_FIELDS):
        form[q] = answers.get(field, ["a", "b", "c"])
    return form


def test_good_form_passes():
    details = _details(purpose="dam cuoi", guests="300")
    form = _form(purpose=["dam cuoi"], guests=["300"])
    fixed, checks = check_form(json.dumps(form, ensure_ascii=False), details)
    assert all(c["passed"] for c in checks) and json.loads(fixed) == form


def test_changed_user_value_is_put_back():
    details = _details(purpose="dam cuoi", budget="15tr")
    form = _form(purpose=["dam cuoi"], budget=["15 trieu VND", "20 trieu"])
    fixed, checks = check_form(json.dumps(form), details)
    assert json.loads(fixed)["Ngan sach?"] == ["15tr"]
    assert {c["name"]: c["passed"] for c in checks}["user_values_kept"] is False


def test_missing_field_without_options_is_flagged():
    form = _form(purpose=["dam cuoi"], theme=[])
    _, checks = check_form(json.dumps(form), _details(purpose="dam cuoi"))
    assert {c["name"]: c["passed"] for c in checks}["options_for_missing"] is False


@pytest.mark.parametrize("raw", ["not json at all", json.dumps({"Command": "x", "only": ["one"]})])
def test_broken_form_is_returned_unchanged_and_flagged(raw):
    fixed, checks = check_form(raw, _details(purpose="x"))
    assert fixed == raw
    assert not all(c["passed"] for c in checks)


# ---------- /try wiring ----------

def test_suggester_returns_the_form_and_an_intake_block(tmp_path, monkeypatch):
    import sys
    from langchain_core.example_selectors import BaseExampleSelector
    from langchain_core.runnables import RunnableLambda
    import modules.services.common as common
    from conftest import import_graph_module
    from modules.services.trace_store import default_store

    class NoExamples(BaseExampleSelector):
        def add_example(self, example):
            return None

        def select_examples(self, input_variables):
            return []

    class Scripted:
        def __init__(self, answers):
            self.answers = answers

        def with_structured_output(self, schema, **kw):
            return RunnableLambda(lambda _: self.answers[schema.__name__])

    monkeypatch.setattr(common, "create_example_selector", lambda *a, **k: NoExamples())
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    sys.modules.pop("modules.services.graphs.event_suggestion.event_suggester", None)
    mod = import_graph_module("modules.services.graphs.event_suggestion.event_suggester")
    models = import_graph_module("modules.services.graphs.event_suggestion.models")
    suggester = mod.EventSuggester("gpt-4o-mini", 0)
    suggester.llm = Scripted({
        "QueryType": models.QueryType(category="EVENT_RELATED", language="Vietnamese"),
        "EventDetails": models.EventDetails(purpose="dam cuoi", guests="300", budget="15tr", deadline=None,
                                            duration=None, location=None, theme=None, activities=None)})
    # The suggestion chain is a plain LLMChain; stand in for its reply with a form that changed the budget.
    model_form = _form(purpose=["dam cuoi"], guests=["300"], budget=["15 trieu"])
    monkeypatch.setattr(suggester, "_suggestion_text", lambda details, language: json.dumps(model_form))

    out = suggester.execute_with_intake("dam cuoi 300 khach 15tr", "c-intake")
    assert json.loads(out["response"])["Ngan sach?"] == ["15tr"]
    assert out["intake"]["template_id"] == "wedding_north" and out["intake"]["next_slot"] == "deadline"
    suggest = next(t for t in default_store().list(workflow="intake") if t["step"] == "suggest")
    assert {c["name"]: c["passed"] for c in suggest["checks"]}["user_values_kept"] is False
    assert suggester.execute_workflow("300 khach", "c-intake")  # the old str API still works
