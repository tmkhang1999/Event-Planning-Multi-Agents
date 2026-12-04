"""Core data model shared by every event type: event, sub-events, tasks, money lines, vendors, people.

Dates are absolute (solar). Each task and payment also keeps its offset from its sub-event, so a date
change recomputes everything in code. Amounts are numbers in the event currency; estimates say so.
"""
import uuid
from datetime import date as Date, datetime
from typing import List, Literal

from pydantic import BaseModel, Field


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class Owner(BaseModel):
    # person: a named member; role: "Nha trai", "Ke toan"; guest_link: someone without an account
    kind: Literal["person", "role", "guest_link"] = "role"
    name: str
    link_id: str | None = None  # the share link that claimed the task, for guest_link owners


class SubEvent(BaseModel):
    id: str = Field(default_factory=new_id)
    key: str
    name: str
    offset_days: int = 0  # from the main event date
    date: Date | None = None


class Task(BaseModel):
    id: str = Field(default_factory=new_id)
    title: str
    sub_event: str | None = None  # SubEvent.key
    offset_days: int | None = None  # from its sub-event date; None for a task with a fixed date
    due_date: Date | None = None
    pinned_date: bool = False  # set by a person; a date shift leaves it alone
    status: Literal["todo", "doing", "done", "skipped"] = "todo"
    owner: Owner | None = None
    approver: str | None = None
    notes: str | None = None
    source: Literal["template", "llm", "user"] = "template"


class MoneyLine(BaseModel):
    id: str = Field(default_factory=new_id)
    title: str
    category: str | None = None
    sub_event: str | None = None
    direction: Literal["out", "in"] = "out"  # in: contributions, sponsors, gifts
    planned: float | None = None
    actual: float | None = None
    is_estimate: bool = True  # template or model figure, not a quote
    estimate_note: str | None = None
    fixed: bool = False  # a figure the user set; the LLM must never change it
    deposit: float | None = None
    deposit_offset_days: int | None = None
    deposit_due: Date | None = None
    balance_offset_days: int | None = None
    balance_due: Date | None = None
    paid: Literal["unpaid", "deposit_paid", "paid"] = "unpaid"
    vendor: str | None = None  # Vendor.id or a name
    evidence: List[str] = Field(default_factory=list)  # links to quotes, receipts, invoices


class Vendor(BaseModel):
    id: str = Field(default_factory=new_id)
    name: str
    contact: str | None = None
    notes: str | None = None


class Person(BaseModel):
    id: str = Field(default_factory=new_id)
    name: str
    role: str | None = None
    side: str | None = None  # e.g. "nha trai", "nha gai", a department
    contact: str | None = None


class ActivityEntry(BaseModel):
    at: datetime = Field(default_factory=datetime.now)
    actor: str | None = None
    source: Literal["user", "command", "template", "system", "share_link"] = "user"
    text: str  # what the person typed or did
    changes: List[str] = Field(default_factory=list)  # what was applied, in plain words


class Event(BaseModel):
    id: str = Field(default_factory=new_id)
    workspace_id: str = "default"
    title: str
    event_type: str
    template_id: str | None = None
    template_version: int | None = None
    template_reviewed: bool = False
    date: Date
    date_read_as: Literal["solar", "lunar"] = "solar"
    lunar_date: str | None = None
    region: str | None = None
    guests: int | None = None
    budget_text: str | None = None
    budget_limit: float | None = None
    currency: str = "VND"
    sub_events: List[SubEvent] = Field(default_factory=list)
    tasks: List[Task] = Field(default_factory=list)
    money_lines: List[MoneyLine] = Field(default_factory=list)
    vendors: List[Vendor] = Field(default_factory=list)
    people: List[Person] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    activity: List[ActivityEntry] = Field(default_factory=list)
    version: int = 1  # bumped on every write; a stale proposal is refused
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
