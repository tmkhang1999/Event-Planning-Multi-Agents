"""Read event dates and relative deadlines from Vietnamese or English text.

The parser proposes candidates; the user confirms one. When the text does not say lunar or solar, both
readings are returned so a person picks, because "15/1" after Tet can mean either.
"""
import calendar
import logging
import re
from datetime import date, timedelta

from utils.lunar import LunarDate, lunar_month_length, lunar_to_solar, solar_to_lunar, next_solar_for_lunar
from utils.vn_parsing import normalize_text

logger = logging.getLogger(__name__)

_WEEKDAYS_VN = ["Thu 2", "Thu 3", "Thu 4", "Thu 5", "Thu 6", "Thu 7", "Chu nhat"]
_LUNAR_MARK = re.compile(r"\b(am lich|am|al|lunar|lich ta|ngay ta)\b")
_SOLAR_MARK = re.compile(r"\b(duong lich|duong|dl|solar)\b")
_MONTH_WORDS = {"gieng": 1, "gieng hai": 1, "chap": 12}

_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})(?:\s*[/.-]\s*(\d{4}|\d{2}))?\b")
_WORDY = re.compile(
    r"\b(?:ngay|mung|mong)?\s*(\d{1,2})\s+thang\s+(\d{1,2}|gieng|chap)(\s+nhuan)?(?:\s+nam\s+(\d{4}))?\b")
_RAM = re.compile(r"\bram\s+thang\s+(\d{1,2}|gieng|chap)(\s+nhuan)?(?:\s+nam\s+(\d{4}))?\b")
_EN_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_EN_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?"
                     r"(?:\s+(\d{4}))?\b")
_EN_MDY = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?"
                     r"(?:\s+(\d{4}))?\b")
_MONTH_ONLY = re.compile(r"\bthang\s+(\d{1,2}|gieng|chap)\b")
# "dau/giua/cuoi thang 2" (start/middle/end of a month): a deadline people give without a day. Read as the
# 1st, the 15th or the month's last day; LAST_DAY stands for the last day until the year is known.
LAST_DAY = 0
_PART_DAYS = {"dau": 1, "early": 1, "giua": 15, "mid": 15, "cuoi": LAST_DAY, "end of": LAST_DAY, "late": LAST_DAY}
_PART_VN = re.compile(r"\b(dau|giua|cuoi)\s+thang\s+(\d{1,2}|gieng|chap)(\s+nhuan)?(?:\s+nam\s+(\d{4}))?\b")
_PART_EN = re.compile(r"\b(early|mid|late|end of)\s*-?\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?"
                      r"(?:\s+(\d{4}))?\b")
_PART_NOTE = {1: "Read as the 1st of the month.", 15: "Read as the 15th of the month.",
              LAST_DAY: "Read as the last day of the month."}

_REL_UNITS = {"ngay": 1, "day": 1, "days": 1, "tuan": 7, "week": 7, "weeks": 7,
              "thang": 30, "month": 30, "months": 30}
_REL = re.compile(r"(\d+)(?:\s*-\s*(\d+))?\s*(ngay|days?|tuan|weeks?|thang|months?)\s*(truoc|before|sau|after)")
_DAY_OF = re.compile(r"\b(ngay su kien|trong ngay|day of|on the day|event day|ngay to chuc)\b")


def _month(token: str) -> int:
    return _MONTH_WORDS[token] if token in _MONTH_WORDS else int(token)


def _year_hint(norm: str, today: date) -> int | None:
    if re.search(r"\bnam sau\b|\bnext year\b", norm):
        return today.year + 1
    if re.search(r"\bnam nay\b|\bthis year\b", norm):
        return today.year
    return None


def describe(solar: date, read_as: str, note: str | None = None, lunar: LunarDate | None = None) -> dict:
    lunar = lunar or solar_to_lunar(solar)
    return {
        "solar": solar.isoformat(),
        "weekday": _WEEKDAYS_VN[solar.weekday()],
        "lunar": f"{lunar.day}/{lunar.month}/{lunar.year}",
        "lunar_leap": lunar.leap,
        "read_as": read_as,
        "note": note,
    }


def _solar_day(d: int, m: int, y: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1] if d == LAST_DAY else d)


def _solar_candidate(d: int, m: int, y: int | None, today: date) -> tuple[dict | None, str | None]:
    try:
        if y is None:
            solar = _solar_day(d, m, today.year)
            if solar < today:
                solar = _solar_day(d, m, today.year + 1)
            return describe(solar, "solar", "No year given; using the next one."), None
        return describe(_solar_day(d, m, y), "solar"), None
    except ValueError:
        return None, f"{d or 'last day'}/{m}{'/' + str(y) if y else ''} is not a valid solar date"


def _lunar_candidate(d: int, m: int, y: int | None, leap: bool, today: date) -> tuple[dict | None, str | None]:
    try:
        if y is None:
            # Day 30 is clamped to 29 in a short month, which is what "the last day" means here.
            solar, ld, note = next_solar_for_lunar(d or 30, m, today, leap)
            note = None if d == LAST_DAY else note
            return describe(solar, "lunar", " ".join(x for x in ("No year given; using the next one.", note) if x),
                            ld), None
        if d == LAST_DAY:
            length = lunar_month_length(m, y, leap)
            if length is None:
                return None, f"Lunar month {m}/{y}{' (leap)' if leap else ''} does not exist"
            d = length
        ld = LunarDate(d, m, y, leap)
        return describe(lunar_to_solar(ld), "lunar", lunar=ld), None
    except ValueError as e:
        return None, str(e)


def parse_event_dates(text, today: date | None = None) -> dict:
    """Return {"candidates": [...], "problems": [...]} for every date in the text.

    Each candidate gives the solar date, weekday, lunar date and how it was read. Nothing here is final.
    """
    today = today or date.today()
    norm = normalize_text(text)
    lunar_marked, solar_marked = bool(_LUNAR_MARK.search(norm)), bool(_SOLAR_MARK.search(norm))
    year_hint = _year_hint(norm, today)
    # day, month, year, leap, how it reads: "lunar" by wording, "solar" by form, or None if unclear
    found: list[tuple[int, int, int | None, bool, str | None]] = []
    taken = []

    for m in _ISO.finditer(norm):
        found.append((int(m.group(3)), int(m.group(2)), int(m.group(1)), False, "solar"))
        taken.append(m.span())
    for m in _EN_DMY.finditer(norm):
        found.append((int(m.group(1)), _EN_MONTHS[m.group(2)], int(m.group(3)) if m.group(3) else None, False, "solar"))
        taken.append(m.span())
    for m in _EN_MDY.finditer(norm):
        if any(a <= m.start() < b for a, b in taken):
            continue
        if m.group(1) == "may" and not m.group(3):
            continue  # "may" is also the unaccented Vietnamese "may" (how many / lucky); need a year to trust it
        found.append((int(m.group(2)), _EN_MONTHS[m.group(1)], int(m.group(3)) if m.group(3) else None, False, "solar"))
        taken.append(m.span())
    for m in _RAM.finditer(norm):
        found.append((15, _month(m.group(1)), int(m.group(3)) if m.group(3) else None, bool(m.group(2)), "lunar"))
        taken.append(m.span())
    for m in _WORDY.finditer(norm):
        if any(a <= m.start() < b for a, b in taken):
            continue
        month_word = m.group(2) in _MONTH_WORDS
        found.append((int(m.group(1)), _month(m.group(2)), int(m.group(4)) if m.group(4) else None,
                      bool(m.group(3)), "lunar" if (month_word or m.group(3)) else None))
        taken.append(m.span())
    for m in _DMY.finditer(norm):
        if any(a <= m.start() < b for a, b in taken):
            continue
        y = m.group(3)
        year = (2000 + int(y) if len(y) == 2 else int(y)) if y else None
        # A full dd/mm/yyyy is almost always solar; lunar dates are rarely written with a year.
        found.append((int(m.group(1)), int(m.group(2)), year, False, "solar" if year else None))
        taken.append(m.span())

    # Start/middle/end of a month counts only when no exact date is given, so "cuoi thang 2, ngay 25/2" is 25/2.
    part_notes = {}
    if not found:
        for m in _PART_EN.finditer(norm):
            found.append((_PART_DAYS[m.group(1)], _EN_MONTHS[m.group(2)], int(m.group(3)) if m.group(3) else None,
                          False, "solar"))
        for m in _PART_VN.finditer(norm):
            month_word = m.group(2) in _MONTH_WORDS
            found.append((_PART_DAYS[m.group(1)], _month(m.group(2)), int(m.group(4)) if m.group(4) else None,
                          bool(m.group(3)), "lunar" if (month_word or m.group(3)) else None))
        part_notes = {i: _PART_NOTE[f[0]] for i, f in enumerate(found)}

    candidates, problems = [], []
    if not found:
        mo = _MONTH_ONLY.search(norm)
        if mo:
            problems.append(f"Only a month is given (thang {mo.group(1)}); please choose a day.")
        else:
            problems.append("No date found in the text.")
        return {"candidates": candidates, "problems": problems}

    for i, (d, m, y, leap, reads_as) in enumerate(found):
        y = y or year_hint
        if reads_as == "lunar" or (lunar_marked and not solar_marked):
            readings = ["lunar"]
        elif reads_as == "solar" or (solar_marked and not lunar_marked):
            readings = ["solar"]
        else:
            readings = ["solar", "lunar"]  # unmarked: show both, the user picks
        for reading in readings:
            if reading == "solar":
                cand, err = _solar_candidate(d, m, y, today)
            else:
                cand, err = _lunar_candidate(d, m, y, leap, today)
            if cand:
                if i in part_notes:
                    cand["note"] = " ".join(x for x in (cand["note"], part_notes[i]) if x)
                if cand["solar"] < today.isoformat():
                    cand["note"] = " ".join(x for x in (cand["note"], "This date has already passed.") if x)
                if len(readings) == 2:
                    cand["note"] = " ".join(x for x in (cand["note"], "Not marked lunar or solar; please confirm.")
                                            if x)
                candidates.append(cand)
            if err:
                problems.append(err)
    for p in problems:
        logger.info("parse_event_dates: %s", p)
    return {"candidates": candidates, "problems": problems}


def parse_relative_offset(text) -> int | None:
    """Days from the event for deadlines like '4 tuan truoc' (-28), '1 day after' (1) or 'day of' (0).

    A range ('2-3 tuan truoc') takes the earlier deadline. A month counts as 30 days.
    """
    norm = normalize_text(text)
    m = _REL.search(norm)
    if m:
        n = max(int(m.group(1)), int(m.group(2) or 0))
        days = n * _REL_UNITS[m.group(3)]
        return -days if m.group(4) in ("truoc", "before") else days
    if _DAY_OF.search(norm):
        return 0
    return None


def due_date(event_date: date, offset_days: int) -> date:
    return event_date + timedelta(days=offset_days)
