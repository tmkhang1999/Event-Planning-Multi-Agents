"""Deterministic parsers for the amounts, durations and topics users type in Vietnamese or English.

LLM output and user text both carry money as "15tr", "1tr5", "2.000.000d", "800k" or "15-20tr", and effort
as "8 gio" or "3 hours". Totals and budget checks must never call float() on such strings directly.
Every parser returns None (and logs why) instead of raising, so one bad cell cannot crash a whole plan.
"""
import logging
import re
import unicodedata

logger = logging.getLogger(__name__)

# Unit words after normalization (lowercase, no diacritics). "cu" is slang for a million.
_MONEY_UNITS = {
    "ty": 1e9, "ti": 1e9, "billion": 1e9, "bn": 1e9,
    "trieu": 1e6, "tr": 1e6, "cu": 1e6, "million": 1e6, "mil": 1e6, "m": 1e6,
    "nghin": 1e3, "ngan": 1e3, "thousand": 1e3, "k": 1e3,
}
_MONEY_UNIT_RE = "|".join(sorted(_MONEY_UNITS, key=len, reverse=True))
# A number, an optional unit (not followed by another letter), and optional digits glued to the unit ("1tr5").
_MONEY_TERM = re.compile(
    r"(?P<num>\d[\d.,]*\d|\d)\s*(?:(?P<unit>" + _MONEY_UNIT_RE + r")(?![a-z])(?P<frac>\d{1,3}(?![\d.,]))?)?"
)
_CURRENCY_WORDS = re.compile(r"(?<=\d)\s*(vnd|dong|d)(?![a-z])|\b(vnd|usd|eur|dong)\b|[$]")

# Hours per unit. A working day is counted as 8 hours and a week as 5 working days (assumption).
_TIME_UNITS = {
    "gio": 1.0, "tieng": 1.0, "hours": 1.0, "hour": 1.0, "hrs": 1.0, "hr": 1.0, "h": 1.0,
    "phut": 1 / 60, "minutes": 1 / 60, "minute": 1 / 60, "mins": 1 / 60, "min": 1 / 60, "p": 1 / 60,
    "ngay": 8.0, "days": 8.0, "day": 8.0,
    "tuan": 40.0, "weeks": 40.0, "week": 40.0,
}
_TIME_UNIT_RE = "|".join(sorted(_TIME_UNITS, key=len, reverse=True))
_TIME_TERM = re.compile(
    r"(?P<num>\d+(?:[.,]\d+)?)\s*(?:(?P<unit>" + _TIME_UNIT_RE + r")(?![a-z])(?P<frac>\d{1,2}(?!\d))?)?"
)

_RANGE_SEP = re.compile(r"\s*(-|~|->|den|toi|to)\s*")

# Words that mark mourning or memorial topics, where a joking tone hurts.
# Matched on normalized text, so "dam gio" also catches the accented spelling.
_SENSITIVE_PATTERNS = [
    r"\bdam gio\b", r"\bngay gio\b", r"\bcung gio\b", r"\bgio dau\b", r"\bgio ong\b", r"\bgio ba\b",
    r"\bgio cha\b", r"\bgio me\b", r"\bgio to\b", r"\bdam tang\b", r"\btang le\b", r"\ble tang\b",
    r"\bdam ma\b", r"\bqua doi\b", r"\bmat roi\b", r"\bvua mat\b", r"\bda mat\b", r"\bta the\b",
    r"\bcau sieu\b", r"\b49 ngay\b", r"\b100 ngay\b", r"\bman tang\b", r"\bxa tang\b", r"\bhoa tang\b",
    r"\bfuneral\b", r"\bmemorial\b", r"\bdeath anniversary\b", r"\bpassed away\b", r"\bcondolence",
    r"\bwake\b", r"\bburial\b", r"\bcremation\b",
]
_SENSITIVE_RE = re.compile("|".join(_SENSITIVE_PATTERNS))


def normalize_text(text) -> str:
    """Lowercase, strip Vietnamese diacritics, map d-stroke to d and long dashes to '-'."""
    if text is None:
        return ""
    s = str(text).replace("\u0111", "d").replace("\u0110", "D")
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("\u2013", "-").replace("\u2014", "-")
    return s.lower().strip()


def _parse_number(raw: str) -> float | None:
    """Read '2.000.000', '2,000,000', '1.5', '1,5' or '1.500' (thousands) as a float."""
    seps = [c for c in raw if c in ".,"]
    if not seps:
        return float(raw)
    if len(set(seps)) == 2:
        # Both kinds present: the last one is the decimal mark ("1,234.5" or "1.234,5").
        dec = raw[max(raw.rfind("."), raw.rfind(","))]
        thou = "," if dec == "." else "."
        return float(raw.replace(thou, "").replace(dec, "."))
    sep = seps[0]
    parts = raw.split(sep)
    if len(parts) > 2:
        if all(len(p) == 3 for p in parts[1:]):
            return float("".join(parts))
        return None
    # One separator: three digits after it means thousands ("1.500"), otherwise a decimal ("1.5").
    if len(parts[1]) == 3:
        return float("".join(parts))
    return float(parts[0] + "." + parts[1])


def _tail_value(digits: str, unit: float) -> float:
    """Value of digits spoken after a unit, as people say it.

    One digit is tenths ("1tr5" = 1.5 million). Two or three digits count the next unit down
    ("1 trieu 50" = 1,050,000, "1 trieu 500" = 1,500,000).
    """
    if len(digits) == 1:
        return int(digits) * unit / 10
    return int(digits) * unit / 1000


def _money_terms(norm: str) -> list[dict]:
    terms = []
    for m in _MONEY_TERM.finditer(norm):
        value = _parse_number(m.group("num"))
        if value is None:
            continue
        unit = m.group("unit")
        if unit:
            mult = _MONEY_UNITS[unit]
            total = value * mult
            if m.group("frac"):
                total += _tail_value(m.group("frac"), mult)
            terms.append({"value": total, "unit": mult, "start": m.start(), "end": m.end()})
        else:
            terms.append({"value": value, "unit": None, "start": m.start(), "end": m.end()})
    return terms


def _group_compounds(norm: str, terms: list[dict]) -> list[dict]:
    """Join '1 ty 200 trieu' or '1 trieu 500' into one amount; keep other terms apart."""
    groups = []
    for t in terms:
        if groups:
            prev = groups[-1]
            between = norm[prev["end"]:t["start"]]
            if between.strip() == "" and prev["unit"] and prev["last_unit"]:
                if t["unit"] and t["unit"] < prev["last_unit"]:
                    prev["value"] += t["value"]
                    prev["last_unit"], prev["end"] = t["unit"], t["end"]
                    continue
                if t["unit"] is None and t["value"] < 1000 and t["value"] == int(t["value"]):
                    # Bare digits after a unit: "1 trieu 5" = 1.5 million, "1 trieu 500" = 1.5 million.
                    prev["value"] += _tail_value(str(int(t["value"])), prev["last_unit"])
                    prev["end"] = t["end"]
                    prev["last_unit"] = None
                    continue
        groups.append({"value": t["value"], "unit": t["unit"], "last_unit": t["unit"],
                       "start": t["start"], "end": t["end"]})
    return groups


def parse_vnd_range(text) -> tuple[float, float] | None:
    """Return (low, high) for an amount or range such as '15-20tr'; a single amount gives (x, x).

    When the text has several amounts ("300 khach, 15tr"), the first one with a unit wins.
    """
    norm = _CURRENCY_WORDS.sub(" ", normalize_text(text))
    groups = _group_compounds(norm, _money_terms(norm))
    if not groups:
        logger.debug("parse_vnd_range: no number in %r", text)
        return None

    # Pair up "A - B" ranges; a bare left side takes the unit of the right side ("15-20tr").
    candidates = []
    i = 0
    while i < len(groups):
        g = groups[i]
        if i + 1 < len(groups) and _RANGE_SEP.fullmatch(norm[g["end"]:groups[i + 1]["start"]]):
            h = groups[i + 1]
            low = g["value"] * (h["unit"] or 1) if g["unit"] is None else g["value"]
            high = h["value"]
            candidates.append({"range": (min(low, high), max(low, high)), "unit": g["unit"] or h["unit"]})
            i += 2
            continue
        candidates.append({"range": (g["value"], g["value"]), "unit": g["unit"]})
        i += 1

    with_unit = [c for c in candidates if c["unit"]]
    return (with_unit or candidates)[0]["range"]


# "1tr5 moi mam, 5 mam", "1tr5/mam x 5 mam", "200k per guest, 80 guests": a rate per unit plus a count.
_PER_UNIT = {"mam": "mam", "ban": "ban", "khach": "khach", "nguoi": "nguoi", "suat": "suat",
             "table": "table", "tables": "table", "guest": "guest", "guests": "guest",
             "person": "person", "people": "person", "head": "person"}
_PER_UNIT_RE = "|".join(sorted(_PER_UNIT, key=len, reverse=True))
_RATE_AFTER = re.compile(r"\s*(?:/|moi|per|each|a)\s*(" + _PER_UNIT_RE + r")(?![a-z])")
_RATE_BEFORE = re.compile(r"(?:moi|per|each)\s*(" + _PER_UNIT_RE + r")\s*:?\s*$")
_COUNT = re.compile(r"(?<![\d.,])(\d+)\s*(" + _PER_UNIT_RE + r")(?![a-z])")


def parse_budget_range(text) -> tuple[float, float] | None:
    """parse_vnd_range for a budget, plus "rate per unit x count" budgets.

    "1tr5 moi mam, 5 mam" is 7.5tr, not 1.5tr. A rate with no count ("1tr5 moi mam") returns None, so the
    caller asks for the total instead of checking the plan against the price of one table.
    """
    rng = parse_vnd_range(text)
    if rng is None:
        return None
    norm = _CURRENCY_WORDS.sub(" ", normalize_text(text))
    for g in _group_compounds(norm, _money_terms(norm)):
        if not g["unit"]:
            continue
        mark = _RATE_AFTER.match(norm, g["end"]) or _RATE_BEFORE.search(norm[:g["start"]])
        if not mark:
            continue
        unit = _PER_UNIT[mark.group(1)]
        # Blank out the rate itself so its digits cannot be read as the count.
        rest = norm[:g["start"]] + " " * (g["end"] - g["start"]) + norm[g["end"]:]
        counts = [int(c.group(1)) for c in _COUNT.finditer(rest) if _PER_UNIT[c.group(2)] == unit]
        if not counts:
            logger.info("parse_budget_range: %r is a rate per %s with no count", text, unit)
            return None
        return (g["value"] * counts[0], g["value"] * counts[0])
    return rng


def parse_vnd_amount(text) -> float | None:
    """Return one amount; a range gives its midpoint. None when nothing can be read."""
    rng = parse_vnd_range(text)
    if rng is None:
        return None
    return (rng[0] + rng[1]) / 2


def parse_effort_hours(text) -> float | None:
    """Return hours for '8 gio', '3 hours', '1h30', '30 phut', '2 ngay' or '2-3 gio' (midpoint)."""
    norm = normalize_text(text)
    terms = []
    for m in _TIME_TERM.finditer(norm):
        value = float(m.group("num").replace(",", "."))
        unit = m.group("unit")
        hours = value * (_TIME_UNITS[unit] if unit else 1.0)
        if unit in ("h", "gio", "tieng") and m.group("frac"):
            hours += int(m.group("frac")) / 60  # "1h30" = 1.5 hours
        terms.append({"hours": hours, "unit": unit, "start": m.start(), "end": m.end(), "raw": value})
    if not terms:
        logger.debug("parse_effort_hours: no number in %r", text)
        return None
    first = terms[0]
    if len(terms) > 1 and _RANGE_SEP.fullmatch(norm[first["end"]:terms[1]["start"]]):
        second = terms[1]
        low = first["raw"] * _TIME_UNITS[second["unit"]] if first["unit"] is None and second["unit"] else first["hours"]
        return (low + second["hours"]) / 2
    return first["hours"]


def format_amount(value: float) -> str:
    """Write a total back as a plain number string the frontend can read ('15000000', '12.5')."""
    if value == int(value):
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def is_sensitive_topic(text) -> bool:
    """True for mourning or memorial topics (funeral, death anniversary), with or without diacritics."""
    return bool(_SENSITIVE_RE.search(normalize_text(text)))


# Letters and marks only Vietnamese uses (French shares e-acute, a-grave, circumflex, so those prove nothing):
# d-stroke, a-breve, o-horn, u-horn, hook above, dot below, tilde over a vowel.
_VI_LETTERS = re.compile("[đĐăĂơƠưƯ]|[aeiouy][̣̉̃]", re.I)
# Common words in event requests, after normalize_text. Place names (Da Nang, Ha Noi) are left out on purpose:
# "wedding in Da Nang" is English.
_VI_WORDS = frozenset("""dam cuoi gio tat nien sinh nhat khach nguoi mam cong ty tiec hoi nghi ong ba noi ngoai
thang ngay tuan truoc sau moi cho va cua trieu nghin ram nha hang gia dinh be con chau hop lop truong ky niem
khai mung tho thoi noi dau xuan to chuc le hoi tan gia dam hoi an uong khoang tam""".split())
_EN_WORDS = frozenset("""the for and of with in at on to a party wedding guests guest people person company days
day birthday student students association offsite meeting conference dinner lunch team family friends event
celebration anniversary reunion launch about around budget is are was were what who whom whose how when
where which why send please pls thanks thank you your yours have has need number there any anything else we
our his her their this these those will would should does did planned cheers perfect great
show list due next week month left still yet not much many total spent cost paid assigned overdue finished
been by from all already now today tomorrow before after between each every only also more less than most
least i im its been if or but just""".split())
# Left out of _EN_WORDS: words that are also unaccented Vietnamese in chat ("can" = can, "that" = that,
# "it" = it, "do" = do/do) or that Vietnamese users type in English anyway (task, deadline, done, ok).
# Short English words that are also Vietnamese chat words without accents ("the" = the/vay, "a" = a/ah,
# "to", "on", "in" = print, "at", "you" in mixed chat). They count as English only next to a word that is
# English alone: "the chi minh lo a" has none, "the venue in Da Nang" has one.
_EN_WEAK = frozenset("the a to on in at".split())
# Words of everyday Vietnamese chat typed without accents (question words, particles, pronouns, common verbs
# of asking about work and money). Event words above are not enough for a chat about tasks.
_VI_CHAT = frozenset("""la hay het roi chua khong ko nhe nha nhi viec lam xong bao nhieu may gi nao ai chi anh em
minh lo coc tien thanh toan nua duoc dc bn vay sao ha oi nhung cac nay kia ay phai can giup ho dum biet xem
lam gui nhan dat chot han tre giao phu trach danh sach khoan muc""".split())


def detect_language(details) -> str | None:
    """'vi' or 'en' for what the user typed (a dict of form fields or a string); None when it gives no sign.

    The prompt alone ("reply in the user's language") fails on Vietnamese typed without accents with a local
    model, so the language is decided here and stated to the model.
    """
    values = details.values() if isinstance(details, dict) else [details]
    text = " ".join(str(v) for v in values if isinstance(v, str))
    if not text.strip():
        return None
    if _VI_LETTERS.search(unicodedata.normalize("NFD", text)):
        return "vi"
    words = re.findall(r"[a-z]+", normalize_text(text))
    vi = sum(w in _VI_WORDS or w in _VI_CHAT for w in words)
    strong = sum(w in _EN_WORDS and w not in _EN_WEAK for w in words)
    en = strong + (sum(w in _EN_WEAK for w in words) if strong else 0)
    if vi > en:
        return "vi"
    if en > vi:
        return "en"
    logger.debug("detect_language: no clear sign in %r (vi=%d, en=%d)", text, vi, en)
    return None


def language_instruction(lang) -> str:
    """One line for a prompt; empty when the language is unknown, so the prompt's own rule applies."""
    if lang == "vi":
        return ("Write every task name, deadline and summary in Vietnamese with full diacritics: "
                "the user wrote in Vietnamese, even if without accents.")
    if lang == "en":
        return "Write every task name, deadline and summary in English: the user wrote in English."
    return ""
