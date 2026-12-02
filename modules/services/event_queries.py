"""Answer questions about one event. The frequent questions are typed queries computed in code; anything
else goes to an LLM that sees only this event's data and must say when the answer is not in it.
"""
import json
import logging
import re
from datetime import date, timedelta

from modules.services.event_model import Event
from modules.services.event_ops import vnd
from utils.vn_parsing import normalize_text

logger = logging.getLogger(__name__)

SUPPORTED = [
    "Con bao nhieu tien? / Ngan sach con lai?",
    "Da chi bao nhieu?",
    "Viec nao tre han?",
    "Tuan nay can lam gi? / Hom nay / Ngay mai",
    "Khoan nao sap phai tra?",
    "Da thu (dong gop) bao nhieu?",
    "Tien do the nao?",
    "Viec cua <ten>?",
]

_MONEY = re.compile(r"\b(tien|ngan sach|budget|money|dong|vnd|chi phi|cost)\b")
_TASKY = re.compile(r"\b(viec|task|cong viec|todo)\b")
_REMAIN = re.compile(r"\b(con lai|con bao nhieu|con du|remaining|left)\b")
_SPENT = re.compile(r"\b(da chi|da tieu|da tra|tieu bao nhieu|chi bao nhieu|spent|paid so far)\b")
_OVERDUE = re.compile(r"\b(tre han|qua han|tre|overdue|late|cham)\b")
_DUE_PAY = re.compile(r"\b(phai tra|can tra|sap tra|thanh toan|tra tien|dat coc|khoan nao|payments?|due|pay)\b")
_INCOME = re.compile(r"\b(da thu|thu duoc|dong gop|gop|tai tro|ung ho|tien mung|income|contributions?|sponsors?)\b")
_PROGRESS = re.compile(r"\b(tien do|xong bao nhieu|xong chua|progress|how far)\b")
_TODAY = re.compile(r"\b(hom nay|today)\b")
_TOMORROW = re.compile(r"\b(ngay mai|tomorrow)\b")
_WEEK = re.compile(r"\b(tuan nay|7 ngay|sap toi|this week|next week|upcoming|sap den)\b")
_OWNER = re.compile(r"\b(viec cua|tasks? (?:of|for)|cua)\s+(?P<who>[a-z0-9 ]+?)(\s+(la gi|gom|co gi|nhung gi))?\s*\??$")
_CROSS = re.compile(r"\b(tat ca su kien|cac su kien|moi su kien|all events|other events|cac dam)\b")


def _tasks_line(tasks) -> str:
    return "; ".join(f"{t.title} ({t.due_date}{', ' + t.owner.name if t.owner else ''})" for t in tasks[:10])


def _answer(intent, answer, data=None, source="typed_query"):
    return {"intent": intent, "answer": answer, "data": data or {}, "source": source}


def _spent(event):
    return sum(m.actual or 0 for m in event.money_lines if m.direction == "out")


def _window(norm: str, today: date):
    if _TODAY.search(norm):
        return today, today, "hom nay"
    if _TOMORROW.search(norm):
        return today + timedelta(days=1), today + timedelta(days=1), "ngay mai"
    if _WEEK.search(norm):
        return today, today + timedelta(days=7), "7 ngay toi"
    return None


def typed_answer(event: Event, question: str, today: date) -> dict | None:
    norm = normalize_text(question)

    if _CROSS.search(norm):
        return _answer("out_of_scope", "Cau hoi nay hoi ve nhieu su kien; o day chi tra loi cho su kien nay. "
                                       f"Xem danh sach o /workspaces/{event.workspace_id}/events.")

    if _OVERDUE.search(norm):
        late = [t for t in event.tasks if t.due_date and t.due_date < today and t.status not in ("done", "skipped")]
        late_pay = [m for m in event.money_lines if m.paid != "paid" and m.direction == "out"
                    and ((m.balance_due and m.balance_due < today)
                         or (m.paid == "unpaid" and m.deposit_due and m.deposit_due < today))]
        text = (f"{len(late)} viec tre han" + (f": {_tasks_line(late)}" if late else "") +
                f". {len(late_pay)} khoan thanh toan qua han" +
                (": " + "; ".join(m.title for m in late_pay) if late_pay else "") + ".")
        return _answer("overdue", text, {"tasks": [t.id for t in late], "payments": [m.id for m in late_pay]})

    window = _window(norm, today)
    if _DUE_PAY.search(norm) and not _TASKY.search(norm):
        start, end, label = window or (today, today + timedelta(days=30), "30 ngay toi")
        due = []
        for m in event.money_lines:
            if m.direction != "out" or m.paid == "paid":
                continue
            if m.paid == "unpaid" and m.deposit_due and start <= m.deposit_due <= end and m.deposit:
                due.append((m.deposit_due, f"Coc {m.title}: {vnd(m.deposit)}", m.id))
            if m.balance_due and start <= m.balance_due <= end:
                remaining = max((m.planned or 0) - (m.actual or 0), 0)
                due.append((m.balance_due, f"Thanh toan {m.title}: {vnd(remaining)}", m.id))
        due.sort()
        text = (f"{label.capitalize()} co {len(due)} khoan can tra" +
                (": " + "; ".join(f"{d.isoformat()} {t}" for d, t, _ in due) if due else "") + ".")
        return _answer("payments_due", text, {"payments": [i for _, _, i in due]})

    if window:
        start, end, label = window
        tasks = [t for t in event.tasks if t.due_date and start <= t.due_date <= end
                 and t.status not in ("done", "skipped")]
        text = f"{label.capitalize()} co {len(tasks)} viec" + (f": {_tasks_line(tasks)}" if tasks else "") + "."
        return _answer("tasks_due", text, {"tasks": [t.id for t in tasks]})

    if _INCOME.search(norm):
        lines = [m for m in event.money_lines if m.direction == "in"]
        got = sum(m.actual or 0 for m in lines)
        if not lines:
            return _answer("income", "Chua co khoan thu hay dong gop nao duoc ghi. Vi du ghi: 'nha noi gop 20tr'.")
        return _answer("income", f"Da nhan {vnd(got)} tu {len(lines)} khoan: " +
                       "; ".join(f"{m.title} {vnd(m.actual)}" for m in lines) + ".", {"total_in": got})

    if _SPENT.search(norm):
        spent = _spent(event)
        return _answer("spent", f"Da chi {vnd(spent)}" + (f" tren ngan sach {vnd(event.budget_limit)}"
                                                          if event.budget_limit else "") + ".", {"spent": spent})

    if _REMAIN.search(norm):
        if _MONEY.search(norm) and not _TASKY.search(norm):
            return _remaining_money(event)
        if _TASKY.search(norm) and not _MONEY.search(norm):
            return _remaining_tasks(event)
        # "con bao nhieu?" alone: show both rather than guess which one was meant.
        money, tasks = _remaining_money(event), _remaining_tasks(event)
        return _answer("remaining_ambiguous", f"{money['answer']} {tasks['answer']}",
                       {**money["data"], **tasks["data"]})

    if _PROGRESS.search(norm):
        return _remaining_tasks(event, intent="progress")

    m = _OWNER.search(norm)
    if m and _TASKY.search(norm) or (m and m.group(1).startswith("task")):
        who = m.group("who").strip()
        mine = [t for t in event.tasks if t.owner and who in normalize_text(t.owner.name)
                and t.status not in ("done", "skipped")]
        who = mine[0].owner.name if mine else who
        return _answer("tasks_by_owner", f"{who}: {len(mine)} viec chua xong" +
                       (f": {_tasks_line(mine)}" if mine else "") + ".", {"tasks": [t.id for t in mine]})
    return None


def _remaining_money(event):
    spent = _spent(event)
    planned = sum(m.planned or 0 for m in event.money_lines if m.direction == "out")
    if event.budget_limit is None:
        return _answer("remaining_money", f"Chua co ngan sach. Da chi {vnd(spent)}, du kien {vnd(planned)}.",
                       {"spent": spent, "planned": planned})
    left = event.budget_limit - spent
    return _answer("remaining_money",
                   f"Ngan sach {vnd(event.budget_limit)}, da chi {vnd(spent)}, con {vnd(left)}. "
                   f"Tong du kien {vnd(planned)}" + (" (vuot ngan sach)." if planned > event.budget_limit else "."),
                   {"budget": event.budget_limit, "spent": spent, "left": left, "planned": planned})


def _remaining_tasks(event, intent="remaining_tasks"):
    done = sum(t.status == "done" for t in event.tasks)
    open_ = [t for t in event.tasks if t.status not in ("done", "skipped")]
    return _answer(intent, f"Da xong {done}/{len(event.tasks)} viec, con {len(open_)} viec.",
                   {"done": done, "total": len(event.tasks), "open": len(open_)})


LLM_QA_PROMPT = """Answer the question about this one event using only the JSON data below.
If the data does not contain the answer, say so plainly and suggest what to record. Do not guess amounts
or dates. Reply briefly in the user's language. Today is {today}.

Event data:
{data}
"""


def event_snapshot_json(event: Event) -> str:
    keep = event.model_dump(mode="json", include={"title", "event_type", "date", "lunar_date", "guests",
                                                  "budget_text", "budget_limit", "currency", "sub_events",
                                                  "tasks", "money_lines", "vendors", "people"})
    return json.dumps(keep, ensure_ascii=False)


def ask(event: Event, question: str, *, today: date | None = None, llm="default") -> dict:
    from modules.services.trace_store import model_name, traced
    today = today or date.today()
    with traced("questions", "typed_query", {"question": question}, subject_id=event.id) as span:
        result = _ask(event, question, today, llm)
        span.step = {"typed_query": "typed_query", "llm_scoped": "llm"}.get(result["source"], "unsupported")
        span.output = {"intent": result["intent"], "answer": result["answer"]}
        span.check("answered", result["source"] != "none")
    return {**result, "trace_id": span.id}


def _ask(event: Event, question: str, today: date, llm) -> dict:
    typed = typed_answer(event, question, today)
    if typed:
        return typed
    from modules.services.command_bar import default_llm
    llm = default_llm() if llm == "default" else llm
    if llm is None:
        return _answer("unsupported", "Chua tra loi duoc cau nay, va AI chua duoc cau hinh. Co the hoi: " +
                       " | ".join(SUPPORTED), {"supported": SUPPORTED}, source="none")
    try:
        from langchain_core.prompts import ChatPromptTemplate
        prompt = ChatPromptTemplate.from_messages([("system", LLM_QA_PROMPT), ("human", "{question}")])
        reply = (prompt | llm).invoke({"today": today.isoformat(), "data": event_snapshot_json(event),
                                       "question": question})
        return _answer("llm", getattr(reply, "content", str(reply)), source="llm_scoped")
    except Exception as e:
        logger.error("Q&A LLM fallback failed: %s", e)
        return _answer("unsupported", f"AI khong tra loi duoc ({type(e).__name__}). Co the hoi: " +
                       " | ".join(SUPPORTED), {"supported": SUPPORTED}, source="none")


_QUESTION = re.compile(r"\?\s*$|\b(bao nhieu|nao|gi|khong|chua|the nao|ra sao|how|what|which|when)\b")


def looks_like_question(text: str) -> bool:
    """True for questions, so the command bar answers them instead of proposing a write."""
    norm = normalize_text(text)
    return bool(_QUESTION.search(text.strip()) or _QUESTION.search(norm))
