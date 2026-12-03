"""Intake decided in code: the event type, which details are filled, missing or unreadable, and whether the
model's suggestion form kept what the user said.

The model extracts details and suggests options; it does not decide what is still needed. Required details
come from the matching template (wedding: date, guests, budget), or a generic set when no template matches.
"""
import json
import logging
import re
from datetime import date
from typing import List

from modules.services.template_planner import INTAKE_SLOTS, TemplateError, load_templates
from utils.vn_dates import parse_event_dates
from utils.vn_parsing import normalize_text, parse_budget_range, parse_vnd_range

logger = logging.getLogger(__name__)

FORM_FIELDS = INTAKE_SLOTS  # order of the questions in the /try form
GENERIC_REQUIRED = ("deadline", "guests")
_TABLES = re.compile(r"\b(mam|ban|tables?)\b")
_COUNT = re.compile(r"(\d+)(?:\s*-\s*(\d+))?")


def detect_template(purpose) -> str | None:
    """Template whose keyword matches the purpose; the longest match wins ('tiec cuoi nam' over 'tiec cuoi')."""
    if not purpose:
        return None
    norm = f" {' '.join(normalize_text(str(purpose)).split())} "
    best, best_len = None, 0
    for t in load_templates().values():
        for kw in t.intake.keywords:
            if f" {kw} " in norm and len(kw) > best_len:
                best, best_len = t.id, len(kw)
    return best


def parse_guest_count(text) -> int | None:
    """'300', '300 khach', '250-300 nguoi' (upper end). Counts of tables ('30 mam') are not guessed:
    a table seats 6 to 10 depending on the region."""
    if text is None:
        return None
    norm = normalize_text(str(text))
    if _TABLES.search(norm):
        return None
    m = _COUNT.search(norm)
    if not m:
        return None
    return max(int(m.group(1)), int(m.group(2) or 0))


def _slot(status, value=None, parsed=None, note=None, options=None):
    return {"status": status, "value": value, "parsed": parsed, "note": note, "options": options}


def _read(field: str, value, today: date) -> dict:
    if value is None or not str(value).strip():
        return _slot("missing")
    value = str(value).strip()
    if field == "deadline":
        found = parse_event_dates(value, today)
        cands = found["candidates"]
        if not cands:
            return _slot("unreadable", value, note=f"Khong doc duoc ngay '{value}'; can ngay cu the, vi du 18/4/2027.")
        if len(cands) > 1:
            return _slot("ambiguous", value, note="Ngay nay co the la duong lich hoac am lich; chon mot.",
                         options=[{"solar": c["solar"], "read_as": c["read_as"], "lunar": c["lunar"]} for c in cands])
        return _slot("filled", value, cands[0]["solar"], cands[0].get("note"))
    if field == "guests":
        count = parse_guest_count(value)
        if count is None:
            note = (f"'{value}' la so mam/ban; can so khach (mot mam 6-10 nguoi tuy vung)."
                    if _TABLES.search(normalize_text(value)) else f"Khong doc duoc so khach '{value}'.")
            return _slot("unreadable", value, note=note)
        return _slot("filled", value, count)
    if field == "budget":
        rng = parse_budget_range(value)
        if rng is None:
            note = (f"'{value}' la gia mot mam/khach; can them so mam/khach hoac tong ngan sach."
                    if parse_vnd_range(value) else f"Khong doc duoc ngan sach '{value}'; vi du 300tr hoac 15-20tr.")
            return _slot("unreadable", value, note=note)
        return _slot("filled", value, [rng[0], rng[1]])
    return _slot("filled", value, value)


def assess_intake(details: dict | None, *, today: date | None = None) -> dict:
    """What is known, what is still needed (in order), assumptions and warnings. Never calls a model."""
    today = today or date.today()
    details = details or {}
    slots = {f: _read(f, details.get(f), today) for f in FORM_FIELDS}
    template_id = detect_template(details.get("purpose"))
    template = load_templates().get(template_id) if template_id else None
    required = ["purpose", *(template.intake.required if template else GENERIC_REQUIRED)]
    missing = [f for f in required if slots[f]["status"] != "filled"]

    assumptions = list(template.intake.assumptions) if template else []
    if template is None and slots["purpose"]["status"] == "filled":
        assumptions.append("Chua co mau cho loai su kien nay; dung bo cau hoi chung.")
    if "budget" not in required and slots["budget"]["status"] == "missing":
        assumptions.append("Chua co ngan sach nen chua kiem tra chi phi.")

    warnings, floor = [], None
    if template and slots["guests"]["status"] == "filled" and slots["budget"]["status"] == "filled":
        from modules.services.budget_fit import check_budget_floor
        try:
            floor = check_budget_floor(template.id, guests=slots["guests"]["parsed"],
                                       budget_text=slots["budget"]["value"])
            if floor["status"] == "too_low":
                warnings.append(floor["message"])
        except TemplateError as e:
            logger.error("Budget floor check skipped for %s: %s", template.id, e)
    return {"template_id": template_id, "slots": slots, "required": required, "missing_required": missing,
            "next_slot": missing[0] if missing else None, "ready": not missing, "assumptions": assumptions,
            "warnings": warnings, "budget_floor": floor}


def check_form(raw: str, details: dict | None) -> tuple[str, List[dict]]:
    """Check the model's /try form: valid JSON, Command plus one question per field, the user's own values
    kept verbatim (repaired in code when changed) and options for every missing field.
    Returns (form text, checks); a form that cannot be mapped is returned unchanged."""
    details = details or {}
    checks = []

    def check(name, passed, detail=None):
        checks.append({"name": name, "passed": bool(passed), **({"detail": detail} if detail else {})})

    try:
        form = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as e:
        check("form_is_json", False, f"{type(e).__name__}: {e}")
        return raw, checks
    check("form_is_json", isinstance(form, dict))
    questions = [k for k in form if k != "Command"] if isinstance(form, dict) else []
    shape_ok = isinstance(form, dict) and "Command" in form and len(questions) == len(FORM_FIELDS)
    check("form_shape", shape_ok, None if shape_ok else f"expected Command + {len(FORM_FIELDS)} questions")
    if not shape_ok:
        return raw, checks

    changed, empty = [], []
    for question, field in zip(questions, FORM_FIELDS):
        given = details.get(field)
        if given is not None and str(given).strip():
            if form[question] != [str(given)]:
                changed.append(f"{field}: {form[question]!r} -> [{str(given)!r}]")
                form[question] = [str(given)]
        elif not isinstance(form[question], list) or not form[question]:
            empty.append(field)
    check("user_values_kept", not changed, "; ".join(changed) or None)
    check("options_for_missing", not empty, ", ".join(empty) or None)
    if changed:
        logger.warning("Form repaired, user values put back: %s", changed)
        return json.dumps(form, ensure_ascii=False), checks
    return raw, checks
