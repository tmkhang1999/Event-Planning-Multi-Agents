"""Turn a typed update ("da coc nha hang 10tr", "doi ngay sang 22/1") into proposed event ops.

Rules handle the frequent updates in code. The LLM is only a fallback for what the rules miss, and it may
only name ids that exist and copy amounts and dates as text; code parses them. Nothing is saved here:
every result is a proposal the user confirms, and when the text fits several readings each one becomes
an option.
"""
import json
import logging
import re
from datetime import date, timedelta
from typing import List, Literal

from pydantic import BaseModel, Field

from modules.services.event_model import Event
from modules.services.event_ops import OPS_ADAPTER, OpError, apply_ops, describe_op, vnd
from utils.vn_dates import parse_event_dates
from utils.vn_parsing import normalize_text, parse_vnd_amount

logger = logging.getLogger(__name__)

_STOP = {"da", "roi", "viec", "task", "cong", "cho", "cua", "the", "va", "la", "nay", "do", "cai", "khoan", "tien",
         "phan", "het", "con", "lai", "xong", "ngay", "sang", "to", "for", "of", "a", "an", "di", "nhe", "nha", "a",
         "voi", "luon", "duoc", "can", "phai", "minh", "toi", "em", "anh", "chi", "da", "vua", "moi"}
# "nha" alone is a filler ("nhe/nha"); "nha hang" keeps its meaning through "hang".
_EVENT_WORDS = re.compile(r"\b(su kien|tiec|dam cuoi|le cuoi|to chuc|event|party|thoi noi|tat nien|ngay cuoi)\b")
_SHIFT_VERB = re.compile(r"\b(doi|chuyen|doi lai|lui|hoan|move|reschedule|postpone|change)\b")
_PAY_VERB = re.compile(r"\b(coc|dat coc|tra|thanh toan|tat toan|chuyen khoan|ck|chi|mua|paid|pay|deposit)\b")
_IN_VERB = re.compile(r"\b(nhan|thu|duoc|gop|dong gop|tai tro|ung ho|received|sponsor)\b")
_DONE = re.compile(r"\b(da xong|xong|hoan thanh|hoan tat|done|finished|completed?)\b")
_NOT_DONE = re.compile(r"\b(chua xong|chua lam|not done|undo)\b")
_DOING = re.compile(r"\b(dang lam|bat dau lam|in progress|started)\b")
_ASSIGN = re.compile(r"\b(giao|phan cong|assign|nho)\b")
_ADD = re.compile(r"^\s*(them|add|tao)\b(\s+(viec|task|cong viec))?\s+(?P<rest>.+)$")
_REMOVE = re.compile(r"^\s*(bo|xoa|huy|remove|delete)\b(\s+(viec|task))?\s+(?P<rest>.+)$")
_QUOTE = re.compile(r"\b(bao gia|gia chot|chot gia|quote|quoted|du kien)\b")
_REL_SHIFT = re.compile(r"\b(lui|hoan|postpone|som|earlier)\b.*?(\d+)\s*(ngay|tuan|thang|days?|weeks?)")
_DATE_BITS = re.compile(r"\b(han|vao|ngay|truoc|sau|luc|before|by|on)?\s*\d{1,2}\s*[/.-]\s*\d{1,2}(\s*[/.-]\s*\d{2,4})?\b"
                        r"|\b\d+\s*(ngay|tuan|thang|days?|weeks?)\s*(truoc|sau|before|after)\b"
                        r"|\b(truoc|sau)\s*\d+\s*(ngay|tuan|thang)\b")


# Two-word names become one token, so "nha hang" does not match every "nha ..." title.
_PHRASES = {"nha hang": "nhahang", "an uong": "anuong", "chup anh": "chupanh", "quay phim": "quayphim",
            "trang diem": "trangdiem", "trang tri": "trangtri", "am thanh": "amthanh", "banh kem": "banhkem",
            "thiep moi": "thiepmoi", "mam cung": "mamcung", "mam qua": "mamqua", "ban nhac": "bannhac"}
# What people say -> words used in template titles.
_SYNONYMS = {"nhahang": {"tiec", "anuong"}, "catering": {"tiec", "anuong"}, "an": {"anuong"},
             "anh": {"chupanh"}, "photo": {"chupanh"}, "thocanh": {"chupanh"}, "video": {"quayphim"},
             "makeup": {"trangdiem"}, "vay": {"vay", "trangdiem"}, "loa": {"amthanh"}, "sound": {"amthanh"},
             "banh": {"banhkem"}, "thiep": {"thiepmoi"}, "decor": {"trangtri"}, "hoa": {"trangtri"},
             "band": {"bannhac"}, "nhac": {"bannhac"}}


def _tokens(text: str) -> List[str]:
    norm = normalize_text(text)
    for phrase, token in _PHRASES.items():
        norm = re.sub(rf"\b{phrase}\b", token, norm)
    return [w for w in re.findall(r"[a-z0-9]+", norm) if w not in _STOP and not w.isdigit()]


def _rank(query: str, items, label) -> list:
    """(score, item) sorted best first; score is the share of query words found in the item's label,
    where a word also counts when one of its synonyms is in the label."""
    q = set(_tokens(query))
    if not q:
        return []
    ranked = []
    for item in items:
        words = set(_tokens(label(item)))
        if not words:
            continue
        hit = sum(1 for w in q if w in words or _SYNONYMS.get(w, set()) & words)
        if hit:
            ranked.append((hit / len(q) + 0.01 * hit, item))
    return sorted(ranked, key=lambda x: -x[0])


def _pick(ranked, threshold=0.6):
    """One clear match, several close ones (the user chooses), or none."""
    ranked = [r for r in ranked if r[0] >= threshold]
    if not ranked:
        return None, []
    close = [r[1] for r in ranked if r[0] >= ranked[0][0] - 0.1]
    return (close[0], close) if len(close) == 1 else (None, close[:3])


def _strip(norm: str, *patterns) -> str:
    for p in patterns:
        norm = p.sub(" ", norm)
    norm = re.sub(r"\b\d[\d.,]*\s*(ty|trieu|tr|cu|k|nghin|ngan|d|dong|vnd)?\d*\b", " ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _option(label: str, ops: list) -> dict:
    return {"label": label, "ops": ops}


def _date_options(event: Event, text: str, today: date):
    parsed = parse_event_dates(text, today)
    rel = _REL_SHIFT.search(normalize_text(text))
    if not parsed["candidates"] and rel:
        n = int(rel.group(2)) * {"n": 1, "t": 7, "d": 1, "w": 7}.get(rel.group(3)[0], 30)
        if rel.group(3).startswith("thang"):
            n = int(rel.group(2)) * 30
        sign = -1 if rel.group(1) in ("som", "earlier") else 1
        new = event.date + timedelta(days=sign * n)
        return [{"solar": new.isoformat(), "read_as": "solar", "lunar": None, "weekday": None}], []
    return parsed["candidates"], parsed["problems"]


def _rule_date(event, text, norm, today):
    if not _SHIFT_VERB.search(norm):
        return None
    candidates, problems = _date_options(event, text, today)
    if not candidates:
        if problems and _EVENT_WORDS.search(norm) or "ngay" in norm:
            return {"status": "not_understood", "options": [], "message": " ".join(problems) or
                    "Chua thay ngay moi. Vi du: 'doi ngay sang 22/1/2027'."}
        return None
    residual = _strip(norm, _SHIFT_VERB, _DATE_BITS, _EVENT_WORDS, _REL_SHIFT)
    task, tasks = (None, []) if _EVENT_WORDS.search(norm) else _pick(_rank(residual, event.tasks, lambda t: t.title))
    options = []
    for c in candidates:
        lunar = f" (am lich {c['lunar']})" if c.get("lunar") else ""
        targets = [task] if task else tasks
        if targets:
            for t in targets:
                options.append(_option(f"Doi han '{t.title}' sang {c['solar']}{lunar}",
                                       [{"op": "set_task_due", "task_id": t.id, "due_date": c["solar"]}]))
        else:
            options.append(_option(f"Doi ngay su kien sang {c['solar']}{lunar}",
                                   [{"op": "shift_event_date", "new_date": c["solar"]}]))
    return {"options": options}


def _rule_money(event, text, norm, today):
    incoming = bool(_IN_VERB.search(norm)) and not _PAY_VERB.search(norm)
    quote = bool(_QUOTE.search(norm))
    if not (_PAY_VERB.search(norm) or incoming or quote):
        return None
    amount = parse_vnd_amount(_DATE_BITS.sub(" ", norm))
    pay_all = bool(re.search(r"\b(het|tat toan|du|full|in full)\b", norm)) and not incoming and not quote
    if amount is not None and amount < 1000:
        amount = None  # a stray small number ("lan 2") is not money
    if amount is None and not pay_all:
        return None
    residual = _strip(norm, _PAY_VERB, _IN_VERB, _QUOTE, _DATE_BITS)
    direction = "in" if incoming else "out"
    lines = [m for m in event.money_lines if m.direction == direction]
    line, close = _pick(_rank(residual, lines, lambda m: f"{m.title} {m.category or ''} {m.vendor or ''}"))
    targets = [line] if line else close
    if quote:
        if not targets:
            return {"status": "not_understood", "options": [],
                    "message": "Khong biet bao gia nay cho khoan nao. Ghi ro ten khoan, vi du 'bao gia chup anh 25tr'."}
        return {"options": [_option(f"Dat '{m.title}' = {vnd(amount)}",
                                    [{"op": "set_planned_amount", "money_line_id": m.id, "amount": amount}])
                            for m in targets]}
    if re.search(r"\b(coc|dat coc|deposit)\b", norm) and amount is not None:
        kind = "deposit"
    elif pay_all:
        kind = "full"
    elif re.search(r"\b(con lai|not|balance)\b", norm):
        kind = "balance"
    else:
        kind = "partial"
    options = [_option(m.title, [{"op": "record_payment", "money_line_id": m.id, "kind": kind, "amount": amount}])
               for m in targets]
    if amount is not None and not line:
        # Nothing matched clearly: offer a new line too, since it is often a new expense or contribution.
        title = re.sub(r"^(da|vua|roi|moi)\s+", "", residual).capitalize() or ("Khoan thu" if incoming else "Khoan chi")
        options.append(_option(f"Khoan moi '{title}'", [{"op": "add_money_line", "title": title, "amount": amount,
                                                        "direction": direction, "paid": True}]))
    if not options:
        return {"status": "not_understood", "options": [],
                "message": "Khong biet khoan nao da thanh toan. Ghi ro ten khoan hoac so tien."}
    return {"options": options}


def _rule_status(event, text, norm, today):
    for pattern, status in ((_NOT_DONE, "todo"), (_DOING, "doing"), (_DONE, "done")):
        if pattern.search(norm):
            residual = _strip(norm, pattern)
            open_tasks = [t for t in event.tasks if t.status != status]
            task, close = _pick(_rank(residual, open_tasks, lambda t: t.title))
            targets = [task] if task else close
            if not targets:
                return {"status": "not_understood", "options": [],
                        "message": "Khong tim thay viec nao khop. Thu ghi them vai chu trong ten viec."}
            return {"options": [_option(t.title, [{"op": "set_task_status", "task_id": t.id, "status": status}])
                                for t in targets]}
    return None


def _rule_assign(event, text, norm, today):
    if not _ASSIGN.search(norm):
        return None
    m = re.search(r"\s(cho|to)\s+(?P<who>[^,.;]+)$", text.strip(), flags=re.IGNORECASE)
    if not m:
        return None
    who = m.group("who").strip()
    residual = _strip(normalize_text(text[:m.start()]), _ASSIGN)
    task, close = _pick(_rank(residual, event.tasks, lambda t: t.title))
    targets = [task] if task else close
    if not targets:
        return {"status": "not_understood", "options": [], "message": "Khong tim thay viec can giao."}
    return {"options": [_option(f"Giao '{t.title}' cho {who}",
                                [{"op": "assign_task", "task_id": t.id, "owner_name": who}]) for t in targets]}


def _due_from_text(event, norm, today):
    rel = re.search(r"\b(?:truoc|before)\s*(\d+)\s*(ngay|tuan)\b|\b(\d+)\s*(ngay|tuan)\s*(?:truoc|before)\b", norm)
    if rel:
        n = int(rel.group(1) or rel.group(3)) * (7 if (rel.group(2) or rel.group(4)) == "tuan" else 1)
        return [(event.date - timedelta(days=n)).isoformat()]
    parsed = parse_event_dates(norm, today)
    return [c["solar"] for c in parsed["candidates"]]


def _rule_add(event, text, norm, today):
    m = _ADD.match(norm)
    if not m:
        return None
    if (_PAY_VERB.search(norm) or _IN_VERB.search(norm)) and parse_vnd_amount(_DATE_BITS.sub(" ", norm)):
        return None  # "them 2tr tien hoa" is money, not a task
    title = _strip(m.group("rest"), _DATE_BITS).capitalize()
    if not title:
        return None
    dues = _due_from_text(event, m.group("rest"), today) or [None]
    return {"options": [_option(f"Them '{title}'" + (f" han {d}" if d else ""),
                                [{"op": "add_task", "title": title, "due_date": d}]) for d in dues]}


def _rule_remove(event, text, norm, today):
    m = _REMOVE.match(norm)
    if not m:
        return None
    task, close = _pick(_rank(m.group("rest"), event.tasks, lambda t: t.title))
    targets = [task] if task else close
    if not targets:
        return {"status": "not_understood", "options": [], "message": "Khong tim thay viec can bo."}
    return {"options": [_option(f"Bo '{t.title}'", [{"op": "remove_task", "task_id": t.id}]) for t in targets]}


RULES = [_rule_remove, _rule_add, _rule_date, _rule_assign, _rule_money, _rule_status]


# ---- LLM fallback -------------------------------------------------------------------------------------------

class LLMOp(BaseModel):
    op: Literal["set_task_status", "assign_task", "set_task_due", "add_task", "remove_task", "record_payment",
                "set_planned_amount", "add_money_line", "set_vendor", "shift_event_date"]
    task_id: str | None = None
    money_line_id: str | None = None
    status: str | None = None
    owner_name: str | None = None
    title: str | None = None
    kind: str | None = None
    direction: str | None = None
    vendor: str | None = None
    paid: bool | None = None
    amount_text: str | None = Field(None, description="The amount exactly as the user wrote it, e.g. '1tr5'")
    date_text: str | None = Field(None, description="The date exactly as the user wrote it, e.g. '22/1 am lich'")


class LLMCommand(BaseModel):
    understood: bool
    ops: List[LLMOp] = Field(default_factory=list)
    question: str | None = Field(None, description="A short question when the update is unclear")


LLM_PROMPT = """You turn a short update about one event into operations on that event.
Use only task ids and payment line ids listed below; never invent ids, amounts or dates.
Copy amounts and dates exactly as the user wrote them into amount_text and date_text; code will parse them.
If the update is unclear or does not change the event (for example it is a question), set understood=false
and ask one short question in the user's language.

Event: {title}, date {date}
Tasks (id | title | due | status | owner):
{tasks}
Payment lines (id | title | direction | planned | actual | paid):
{lines}
"""


def snapshot(event: Event) -> dict:
    tasks = "\n".join(f"{t.id} | {t.title} | {t.due_date} | {t.status} | {t.owner.name if t.owner else '-'}"
                      for t in event.tasks)
    lines = "\n".join(f"{m.id} | {m.title} | {m.direction} | {m.planned} | {m.actual} | {m.paid}"
                      for m in event.money_lines)
    return {"title": event.title, "date": event.date.isoformat(), "tasks": tasks or "-", "lines": lines or "-"}


def _llm_options(event: Event, text: str, today: date, llm) -> dict:
    from langchain_core.prompts import ChatPromptTemplate
    prompt = ChatPromptTemplate.from_messages([("system", LLM_PROMPT), ("human", "{text}")])
    result = (prompt | llm.with_structured_output(LLMCommand)).invoke({**snapshot(event), "text": text})
    if not result.understood or not result.ops:
        return {"status": "not_understood", "options": [], "message": result.question or "Chua hieu cap nhat nay."}
    ops, date_choices, problems = [], None, []
    for o in result.ops:
        op = {k: v for k, v in o.model_dump().items() if v is not None and k not in ("amount_text", "date_text")}
        if o.amount_text is not None:
            amount = parse_vnd_amount(o.amount_text)
            if amount is None:
                problems.append(f"Khong doc duoc so tien '{o.amount_text}'.")
                continue
            op["amount"] = amount
        if o.date_text is not None:
            cands = parse_event_dates(o.date_text, today)["candidates"]
            if not cands:
                problems.append(f"Khong doc duoc ngay '{o.date_text}'.")
                continue
            key = "new_date" if o.op == "shift_event_date" else "due_date"
            op[key] = cands[0]["solar"]
            if len(cands) > 1 and date_choices is None:
                date_choices = (len(ops), key, [c["solar"] for c in cands])
        ops.append(op)
    if not ops:
        return {"status": "not_understood", "options": [], "message": " ".join(problems)}
    options = [_option("", ops)]
    if date_choices:
        idx, key, values = date_choices
        options = []
        for v in values:
            variant = [dict(o) for o in ops]
            variant[idx][key] = v
            options.append(_option(f"Ngay {v}", variant))
    return {"options": options, "problems": problems}


# Fallback model. On 12 updates the rules miss, gpt-6-luna got 11 right and gpt-4o-mini 3 (it asked back or
# wrote ops that fail validation), Dec 2026; tests/realistic/command_bar_eval.py. PLANZ_MODEL overrides it.
DEFAULT_COMMAND_MODEL = "gpt-6-luna"


def default_llm():
    """A chat model when OpenAI or a local server is configured, else None (rules only)."""
    import os
    from modules.services import llm
    if not llm.configured():
        return None
    model = os.getenv("PLANZ_MODEL", "").strip() or DEFAULT_COMMAND_MODEL
    return llm.chat_model(model, temperature=0, role="fast")


def interpret(event: Event, text: str, *, today: date | None = None, llm="default") -> dict:
    """Return {"status", "source", "message", "options": [{"label", "ops", "preview"}], "trace_id"}.

    status: "proposed" (one option), "needs_choice" (several), "not_understood". Nothing is applied.
    The trace's outcome is set later, when the user confirms or rejects a proposal.
    """
    from modules.services.trace_store import traced
    with traced("command_bar", "interpret", {"text": text, "event_version": event.version},
                subject_id=event.id) as span:
        result = _interpret(event, text, today=today, llm=llm)
        span.step = result["source"]
        span.output = {"status": result["status"], "options": [o["ops"] for o in result["options"]],
                       "problems": result["problems"], "message": result["message"]}
        span.check("understood", result["status"] != "not_understood")
        span.check("all_options_valid", not result["problems"], "; ".join(result["problems"]) or None)
    result["trace_id"] = span.id
    for option in result["options"]:
        option["trace_id"] = span.id
    return result


def _interpret(event: Event, text: str, *, today: date | None, llm) -> dict:
    today = today or date.today()
    norm = normalize_text(text)
    result, source = None, "rules"
    for rule in RULES:
        result = rule(event, text, norm, today)
        if result is not None:
            break
    # A rule that knew the verb but not the target ("bo cai do di") still lets the LLM try.
    if result is None or result.get("status") == "not_understood":
        rule_result = result
        llm = default_llm() if llm == "default" else llm
        if llm is None:
            return rule_result and {**rule_result, "source": "rules", "problems": []} or {
                "status": "not_understood", "source": "rules", "options": [], "problems": [],
                "message": "Chua hieu cap nhat nay, va AI chua duoc cau hinh. Vi du: 'da coc nha hang 10tr', "
                           "'xong dat banh kem', 'doi ngay sang 22/1/2027', 'giao in thiep cho Lan'."}
        source = "llm"
        try:
            result = _llm_options(event, text, today, llm)
        except Exception as e:  # bad key, network, parse error
            logger.error("Command LLM fallback failed: %s", e)
            message = f"AI khong tra loi duoc ({type(e).__name__}); hay thu cach viet khac."
            if rule_result:
                message = f"{rule_result['message']} {message}"
            return {"status": "not_understood", "source": "llm", "options": [], "problems": [], "message": message}

    # Dry-run every option on a copy, so the user is never offered something that cannot be applied.
    valid, problems = [], list(result.get("problems", []))
    for option in result.get("options", []):
        try:
            ops = OPS_ADAPTER.validate_python(option["ops"])
            apply_ops(event.model_copy(deep=True), ops, text=text)
            option["preview"] = [describe_op(event, o) for o in ops]
            option["ops"] = [o.model_dump(mode="json") for o in ops]
            option["label"] = option["label"] or "; ".join(option["preview"])
            valid.append(option)
        except (OpError, ValueError) as e:
            problems.append(str(e).splitlines()[0])
    status = result.get("status") or ("proposed" if len(valid) == 1 else "needs_choice" if valid else "not_understood")
    message = result.get("message") or (
        "Xac nhan de luu." if status == "proposed" else
        "Co nhieu cach hieu, chon mot." if status == "needs_choice" else "Chua hieu cap nhat nay.")
    if problems and status == "not_understood":
        message = f"{message} {' '.join(problems)}".strip()
    return {"status": status, "source": source, "message": message, "options": valid, "problems": problems}
