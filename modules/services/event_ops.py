"""Typed writes on an event. Every change to an event goes through apply_ops, whether it comes from a
tick box, the command bar or an LLM proposal, so validation and the activity log live in one place.
"""
import logging
from datetime import date
from typing import Annotated, List, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter

from modules.services.event_model import ActivityEntry, Event, MoneyLine, Owner, Task
from modules.services.template_planner import shift_event_date

logger = logging.getLogger(__name__)


class SetTaskStatus(BaseModel):
    op: Literal["set_task_status"] = "set_task_status"
    task_id: str
    status: Literal["todo", "doing", "done", "skipped"]


class AssignTask(BaseModel):
    op: Literal["assign_task"] = "assign_task"
    task_id: str
    owner_name: str
    owner_kind: Literal["person", "role", "guest_link"] = "person"
    link_id: str | None = None


class SetTaskDue(BaseModel):
    op: Literal["set_task_due"] = "set_task_due"
    task_id: str
    due_date: date


class AddTask(BaseModel):
    op: Literal["add_task"] = "add_task"
    title: str
    due_date: date | None = None
    sub_event: str | None = None
    owner_name: str | None = None


class RemoveTask(BaseModel):
    op: Literal["remove_task"] = "remove_task"
    task_id: str


class RecordPayment(BaseModel):
    op: Literal["record_payment"] = "record_payment"
    money_line_id: str
    kind: Literal["deposit", "balance", "full", "partial"]
    amount: float | None = None  # None with "full" means the planned amount


class SetPlannedAmount(BaseModel):
    op: Literal["set_planned_amount"] = "set_planned_amount"
    money_line_id: str
    amount: float


class AddMoneyLine(BaseModel):
    op: Literal["add_money_line"] = "add_money_line"
    title: str
    amount: float | None = None
    direction: Literal["out", "in"] = "out"
    paid: bool = False  # True when the user reports money already spent or received
    category: str | None = None
    due_date: date | None = None


class SetVendor(BaseModel):
    op: Literal["set_vendor"] = "set_vendor"
    money_line_id: str
    vendor: str


class ShiftEventDate(BaseModel):
    op: Literal["shift_event_date"] = "shift_event_date"
    new_date: date


EventOp = Annotated[Union[SetTaskStatus, AssignTask, SetTaskDue, AddTask, RemoveTask, RecordPayment,
                          SetPlannedAmount, AddMoneyLine, SetVendor, ShiftEventDate], Field(discriminator="op")]
OPS_ADAPTER = TypeAdapter(List[EventOp])


def vnd(amount: float | None) -> str:
    """Amount for people to read: 15000000 -> '15.000.000'."""
    if amount is None:
        return "?"
    whole = int(round(amount))
    return f"{whole:,}".replace(",", ".")


def _task(event: Event, task_id: str) -> Task | None:
    return next((t for t in event.tasks if t.id == task_id), None)


def _line(event: Event, line_id: str) -> MoneyLine | None:
    return next((m for m in event.money_lines if m.id == line_id), None)


def describe_op(event: Event, op) -> str:
    """One line in plain words, shown before the user confirms."""
    task = _task(event, getattr(op, "task_id", "")) if hasattr(op, "task_id") else None
    line = _line(event, getattr(op, "money_line_id", "")) if hasattr(op, "money_line_id") else None
    t = f"'{task.title}'" if task else "(unknown task)"
    m = f"'{line.title}'" if line else "(unknown payment line)"
    if isinstance(op, SetTaskStatus):
        return f"Danh dau {t}: {op.status}"
    if isinstance(op, AssignTask):
        return f"Giao {t} cho {op.owner_name}"
    if isinstance(op, SetTaskDue):
        return f"Doi han {t} sang {op.due_date.isoformat()}"
    if isinstance(op, AddTask):
        due = f", han {op.due_date.isoformat()}" if op.due_date else ", chua co han"
        return f"Them viec '{op.title}'{due}"
    if isinstance(op, RemoveTask):
        return f"Bo viec {t}"
    if isinstance(op, RecordPayment):
        label = {"deposit": "da coc", "balance": "da tra phan con lai", "full": "da thanh toan het",
                 "partial": "da tra"}[op.kind]
        amount = vnd(op.amount) if op.amount is not None else (vnd(line.planned) if line else "?")
        return f"Ghi nhan {label} {amount} cho {m}"
    if isinstance(op, SetPlannedAmount):
        return f"Dat so tien du kien cua {m} la {vnd(op.amount)} (con so do ban nhap, AI khong duoc sua)"
    if isinstance(op, AddMoneyLine):
        kind = "khoan thu" if op.direction == "in" else "khoan chi"
        state = " (da tra)" if op.paid and op.direction == "out" else (" (da nhan)" if op.paid else "")
        return f"Them {kind} '{op.title}' {vnd(op.amount)}{state}"
    if isinstance(op, SetVendor):
        return f"Gan nha cung cap '{op.vendor}' cho {m}"
    if isinstance(op, ShiftEventDate):
        return f"Doi ngay su kien tu {event.date.isoformat()} sang {op.new_date.isoformat()} (moi han chua xong doi theo)"
    return str(op)


class OpError(ValueError):
    pass


def apply_ops(event: Event, ops, *, text: str, actor: str | None = None,
              source: str = "user") -> tuple[Event, List[str]]:
    """Validate every op first, then apply them all; nothing is applied if one is invalid."""
    ops = OPS_ADAPTER.validate_python([o if isinstance(o, dict) else o.model_dump() for o in ops])
    for op in ops:
        if hasattr(op, "task_id") and _task(event, op.task_id) is None:
            raise OpError(f"{op.op}: no task with id '{op.task_id}'")
        if hasattr(op, "money_line_id") and _line(event, op.money_line_id) is None:
            raise OpError(f"{op.op}: no payment line with id '{op.money_line_id}'")
        if isinstance(op, (RecordPayment, SetPlannedAmount, AddMoneyLine)) and op.amount is not None \
                and op.amount < 0:
            raise OpError(f"{op.op}: amount cannot be negative")
        if isinstance(op, RecordPayment) and op.amount is None:
            line = _line(event, op.money_line_id)
            if op.kind in ("deposit", "partial") or line.planned is None:
                raise OpError(f"record_payment: give the amount paid for '{line.title}'")

    changes = []
    for op in ops:
        changes.append(describe_op(event, op))  # describe before applying, so names match what the user saw
        if isinstance(op, SetTaskStatus):
            _task(event, op.task_id).status = op.status
        elif isinstance(op, AssignTask):
            _task(event, op.task_id).owner = Owner(kind=op.owner_kind, name=op.owner_name, link_id=op.link_id)
        elif isinstance(op, SetTaskDue):
            task = _task(event, op.task_id)
            task.due_date, task.pinned_date = op.due_date, True
        elif isinstance(op, AddTask):
            event.tasks.append(Task(title=op.title, due_date=op.due_date, sub_event=op.sub_event, source="user",
                                    pinned_date=op.due_date is not None,
                                    owner=Owner(kind="person", name=op.owner_name) if op.owner_name else None))
        elif isinstance(op, RemoveTask):
            event.tasks = [t for t in event.tasks if t.id != op.task_id]
        elif isinstance(op, RecordPayment):
            line = _line(event, op.money_line_id)
            amount = op.amount if op.amount is not None else (
                max((line.planned or 0) - (line.actual or 0), 0) if op.kind in ("full", "balance") else None)
            if amount is None:
                raise OpError(f"record_payment: no amount for '{line.title}'")
            line.actual = (line.actual or 0) + amount
            if op.kind == "deposit":
                line.deposit = amount
                line.paid = "deposit_paid"
            elif op.kind in ("full", "balance"):
                line.paid = "paid"
            elif line.paid == "unpaid":
                line.paid = "deposit_paid"
        elif isinstance(op, SetPlannedAmount):
            line = _line(event, op.money_line_id)
            line.planned, line.fixed, line.is_estimate = op.amount, True, False
            line.estimate_note = "Set by the user."
        elif isinstance(op, AddMoneyLine):
            event.money_lines.append(MoneyLine(
                title=op.title, category=op.category, direction=op.direction, planned=op.amount,
                actual=op.amount if op.paid else None, paid="paid" if op.paid else "unpaid",
                is_estimate=False, fixed=op.amount is not None, balance_due=op.due_date,
                estimate_note="Added by the user."))
        elif isinstance(op, SetVendor):
            _line(event, op.money_line_id).vendor = op.vendor
        elif isinstance(op, ShiftEventDate):
            result = shift_event_date(event, op.new_date)
            changes.append(f"{len(result['changes'])} han va ngay thanh toan doi theo")
            for v in result["vendors_to_call"]:
                changes.append(f"Can bao lai nha cung cap: {v['vendor'] or v['money_line']}")

    event.tasks.sort(key=lambda t: (t.due_date is None, t.due_date or date.max))
    event.version += 1
    event.activity.append(ActivityEntry(actor=actor, source=source, text=text, changes=changes))
    logger.info("Event %s v%s: %s", event.id, event.version, changes)
    return event, changes
