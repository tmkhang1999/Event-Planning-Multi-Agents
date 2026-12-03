"""Build an event plan from a reviewed template, in plain code: absolute dates, tasks, money lines.

The template is the source of truth for structure and customs. An LLM may later suggest tailoring on top,
as suggestions the user accepts; it never edits the template or the user's fixed figures.
"""
import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import List, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

from modules.services.event_model import Event, MoneyLine, Owner, SubEvent, Task
from utils.lunar import LunarDate, lunar_to_solar, solar_to_lunar
from utils.vn_dates import describe
from utils.vn_parsing import format_amount, parse_budget_range

logger = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"


class TemplateSubEvent(BaseModel):
    key: str
    name: str
    offset_days: int = 0
    optional: bool = False
    default_on: bool = True


class TemplateTask(BaseModel):
    title: str
    sub_event: str
    offset_days: int
    owner_role: str | None = None
    approver_role: str | None = None
    notes: str | None = None
    optional: bool = False


class TemplateMoney(BaseModel):
    title: str
    category: str | None = None
    basis: Literal["share", "per_guest", "fixed"]
    sub_event: str | None = None
    share: float | None = None
    per_guest_low: float | None = None
    per_guest_high: float | None = None
    amount: float | None = None
    source: str | None = None
    deposit_share: float | None = None
    deposit_offset_days: int | None = None
    balance_offset_days: int | None = None


class TemplateMoneyBlock(BaseModel):
    note: str | None = None
    deposit_note: str | None = None
    lines: List[TemplateMoney] = Field(default_factory=list)


# Details the /try form collects, in its order; 'deadline' holds the event date.
INTAKE_SLOTS = ("purpose", "guests", "budget", "deadline", "duration", "location", "theme", "activities")


class TemplateIntake(BaseModel):
    keywords: List[str] = Field(default_factory=list)  # ASCII, matched on normalized purpose text
    required: List[str] = Field(default_factory=list)  # besides purpose, which is always required
    assumptions: List[str] = Field(default_factory=list)  # told to the user when this template is picked

    @model_validator(mode="after")
    def _known_slots(self):
        unknown = set(self.required) - set(INTAKE_SLOTS)
        if unknown:
            raise ValueError(f"unknown intake slots {sorted(unknown)}; known: {INTAKE_SLOTS}")
        return self


class Template(BaseModel):
    id: str
    version: int
    name: str
    event_type: str
    region: str | None = None
    reviewed: bool = False
    reviewed_by: str | None = None
    sensitive: bool = False
    notes: List[str] = Field(default_factory=list)
    sources: List[str] = Field(default_factory=list)
    date_rule: str | None = None
    sub_events: List[TemplateSubEvent]
    tasks: List[TemplateTask]
    money: TemplateMoneyBlock = Field(default_factory=TemplateMoneyBlock)
    intake: TemplateIntake = Field(default_factory=TemplateIntake)

    @model_validator(mode="after")
    def _check_refs(self):
        keys = {s.key for s in self.sub_events}
        bad = [t.title for t in self.tasks if t.sub_event not in keys]
        bad += [m.title for m in self.money.lines if m.sub_event and m.sub_event not in keys]
        if bad:
            raise ValueError(f"template {self.id}: unknown sub_event in {bad}")
        shares = sum(m.share or 0 for m in self.money.lines if m.basis == "share")
        if self.money.lines and abs(shares - 1) > 1e-6:
            raise ValueError(f"template {self.id}: money shares add up to {shares}, expected 1")
        return self


class TemplateError(ValueError):
    pass


def load_templates(directory: Path | None = None) -> dict[str, Template]:
    """Load and validate every template; a broken file is skipped with a logged reason, never served."""
    templates = {}
    for path in sorted((directory or TEMPLATE_DIR).glob("*.json")):
        try:
            t = Template.model_validate(json.loads(path.read_text(encoding="utf-8")))
            templates[t.id] = t
        except (json.JSONDecodeError, ValidationError, ValueError) as e:
            logger.error("Template %s skipped: %s", path.name, e)
    return templates


def get_template(template_id: str, directory: Path | None = None) -> Template:
    templates = load_templates(directory)
    if template_id not in templates:
        raise TemplateError(f"Unknown template '{template_id}'. Available: {sorted(templates)}")
    return templates[template_id]


def _add(d: date | None, days: int | None) -> date | None:
    return None if d is None or days is None else d + timedelta(days=days)


def _money_lines(template: Template, guests: int | None, budget_limit: float | None,
                 sub_dates: dict, warnings: list) -> List[MoneyLine]:
    # Lines of sub-events the user left out are dropped, and the remaining shares are scaled back to 100%.
    kept = [m for m in template.money.lines if m.sub_event is None or m.sub_event in sub_dates]
    share_sum = sum(m.share or 0 for m in kept if m.basis == "share")
    scale = 1 / share_sum if share_sum else 1.0
    lines, per_guest_total = [], 0.0
    for m in kept:
        if m.basis == "per_guest":
            if not guests:
                warnings.append(f"'{m.title}' is priced per guest; add a guest count to estimate it.")
                planned, note = None, f"Per guest {format_amount(m.per_guest_low)}-{format_amount(m.per_guest_high)}"
            else:
                low, high = guests * m.per_guest_low, guests * m.per_guest_high
                planned = (low + high) / 2
                per_guest_total += planned
                note = (f"Estimate: {guests} guests x {format_amount(m.per_guest_low)}-"
                        f"{format_amount(m.per_guest_high)} = {format_amount(low)}-{format_amount(high)}. "
                        f"Source: {m.source}")
            lines.append((m, planned, note))
        elif m.basis == "fixed":
            lines.append((m, m.amount, "Template amount"))
        else:
            lines.append((m, None, None))

    remainder = None if budget_limit is None else budget_limit - per_guest_total
    if remainder is not None and remainder < 0:
        warnings.append(f"Per-guest costs alone ({format_amount(per_guest_total)}) exceed the budget "
                        f"({format_amount(budget_limit)}).")
        remainder = 0.0

    result = []
    for m, planned, note in lines:
        if m.basis == "share":
            pct = round(m.share * scale * 100)
            if remainder is None:
                note = f"{pct}% of the budget left after per-guest costs; add a budget to estimate it."
            else:
                planned = round(remainder * m.share * scale, -3)
                note = f"{pct}% of the budget left after per-guest costs. {template.money.note}"
        sub_date = sub_dates.get(m.sub_event) if m.sub_event else sub_dates.get("__main__")
        deposit = round(planned * m.deposit_share, -3) if planned and m.deposit_share else None
        result.append(MoneyLine(
            title=m.title, category=m.category, sub_event=m.sub_event, planned=planned, estimate_note=note,
            deposit=deposit,
            deposit_offset_days=m.deposit_offset_days if deposit else None,
            deposit_due=_add(sub_date, m.deposit_offset_days) if deposit else None,
            balance_offset_days=m.balance_offset_days,
            balance_due=_add(sub_date, m.balance_offset_days),
        ))
    return result


def chosen_sub_events(template: Template, sub_events: List[str] | None) -> List[TemplateSubEvent]:
    """Required sub-events plus the optional ones picked (None = template defaults)."""
    if sub_events is not None:
        unknown = set(sub_events) - {s.key for s in template.sub_events}
        if unknown:
            raise TemplateError(f"Unknown sub-events {sorted(unknown)} for template '{template.id}'")
    return [s for s in template.sub_events
            if (not s.optional) or (s.key in sub_events if sub_events is not None else s.default_on)]


def build_event(template_id: str, event_date: date, *, title: str | None = None, guests: int | None = None,
                budget_text: str | None = None, workspace_id: str = "default", date_read_as: str = "solar",
                sub_events: List[str] | None = None, today: date | None = None,
                directory: Path | None = None) -> Event:
    """Create an event from a template. Every date is absolute; every estimate says it is one."""
    template = get_template(template_id, directory)
    today = today or date.today()
    warnings = []
    if not template.reviewed:
        warnings.append(f"Template '{template.id}' v{template.version} is a draft and has not been reviewed yet.")

    chosen = chosen_sub_events(template, sub_events)
    chosen_keys = {s.key for s in chosen}
    subs = [SubEvent(key=s.key, name=s.name, offset_days=s.offset_days, date=_add(event_date, s.offset_days))
            for s in chosen]
    sub_dates = {s.key: s.date for s in subs}
    sub_dates["__main__"] = event_date

    tasks = []
    for t in template.tasks:
        if t.sub_event not in chosen_keys:
            continue
        due = _add(sub_dates[t.sub_event], t.offset_days)
        tasks.append(Task(title=t.title, sub_event=t.sub_event, offset_days=t.offset_days, due_date=due,
                          owner=Owner(kind="role", name=t.owner_role) if t.owner_role else None,
                          approver=t.approver_role, notes=t.notes))
    tasks.sort(key=lambda t: t.due_date)
    overdue = [t for t in tasks if t.due_date < today]
    if overdue:
        warnings.append(f"{len(overdue)} task(s) were due before today; the plan is tighter than the template "
                        f"assumes. Earliest: '{overdue[0].title}' on {overdue[0].due_date.isoformat()}.")

    budget_limit = None
    if budget_text:
        rng = parse_budget_range(budget_text)
        if rng is None:
            warnings.append(f"Budget '{budget_text}' could not be read as an amount; money lines have no estimate.")
        else:
            budget_limit = rng[1]

    money = _money_lines(template, guests, budget_limit, sub_dates, warnings)
    late_pay = [m for m in money if (m.deposit_due and m.deposit_due < today)
                or (m.balance_due and m.balance_due < today)]
    if late_pay:
        warnings.append(f"{len(late_pay)} payment date(s) fall before today (e.g. '{late_pay[0].title}'); "
                        "agree new dates with the vendors.")
    if template.money.deposit_note:
        warnings.append(template.money.deposit_note)

    return Event(
        workspace_id=workspace_id, title=title or template.name, event_type=template.event_type,
        template_id=template.id, template_version=template.version, template_reviewed=template.reviewed,
        date=event_date, date_read_as=date_read_as, lunar_date=describe(event_date, date_read_as)["lunar"],
        region=template.region, guests=guests, budget_text=budget_text, budget_limit=budget_limit,
        sub_events=subs, tasks=tasks, money_lines=money, warnings=warnings,
    )


def shift_event_date(event: Event, new_date: date) -> dict:
    """Move the event and recompute every relative date in code. Done tasks and pinned dates stay put.

    Returns the changes and the vendors to call, i.e. payments already made or tied to a named vendor.
    """
    old_date = event.date
    if new_date == old_date:
        return {"event": event, "changes": [], "vendors_to_call": [], "note": "The date did not change."}
    changes = []
    sub_dates = {"__main__": new_date}
    for s in event.sub_events:
        new = _add(new_date, s.offset_days)
        if new != s.date:
            changes.append({"kind": "sub_event", "title": s.name, "old": str(s.date), "new": str(new)})
        s.date = new
        sub_dates[s.key] = new

    for t in event.tasks:
        if t.offset_days is None or t.pinned_date or t.status in ("done", "skipped"):
            continue
        new = _add(sub_dates.get(t.sub_event, new_date), t.offset_days)
        if new != t.due_date:
            changes.append({"kind": "task", "title": t.title, "old": str(t.due_date), "new": str(new)})
            t.due_date = new

    vendors_to_call = []
    for m in event.money_lines:
        base = sub_dates.get(m.sub_event, new_date) if m.sub_event else new_date
        if m.paid == "unpaid" and m.deposit_offset_days is not None:
            m.deposit_due = _add(base, m.deposit_offset_days)
        if m.paid != "paid" and m.balance_offset_days is not None:
            new = _add(base, m.balance_offset_days)
            if new != m.balance_due:
                changes.append({"kind": "payment", "title": m.title, "old": str(m.balance_due), "new": str(new)})
            m.balance_due = new
        if m.vendor or m.paid != "unpaid":
            vendors_to_call.append({"money_line": m.title, "vendor": m.vendor, "paid": m.paid,
                                    "why": "Booked or paid for the old date; confirm the new date with the vendor."})

    event.date = new_date
    event.lunar_date = describe(new_date, "solar")["lunar"]
    event.date_read_as = "solar"
    event.tasks.sort(key=lambda t: (t.due_date is None, t.due_date))
    return {"event": event, "changes": changes, "vendors_to_call": vendors_to_call,
            "note": f"Moved from {old_date.isoformat()} to {new_date.isoformat()}."}


def first_birthday_options(birth_date: date, today: date | None = None) -> dict:
    """Date options for a thoi noi. The family picks; customs differ, so nothing here is a recommendation."""
    try:
        solar = birth_date.replace(year=birth_date.year + 1)
    except ValueError:  # born on 29 Feb
        solar = date(birth_date.year + 1, 3, 1)
    born = solar_to_lunar(birth_date)
    options = [describe(solar, "solar", "Solar first birthday.")]
    problems = []
    try:
        lunar = lunar_to_solar(LunarDate(born.day, born.month, born.year + 1, False))
        options.append(describe(lunar, "lunar", "Lunar first birthday (same lunar day and month)."))
        for days, label in ((1, "1 day"), (2, "2 days")):
            earlier = lunar - timedelta(days=days)
            options.append(describe(earlier, "lunar",
                                    f"Lunar first birthday minus {label}: some families follow this rule."))
    except ValueError as e:
        problems.append(f"Lunar first birthday could not be computed: {e}")
    today = today or date.today()
    for o in options:
        if o["solar"] < today.isoformat():
            o["note"] = f"{o['note']} This date has already passed."
    return {"birth_date": birth_date.isoformat(), "birth_lunar": f"{born.day}/{born.month}/{born.year}",
            "options": options, "problems": problems,
            "note": "Customs differ by family and region; the family chooses the date."}


def event_summary(event: Event) -> dict:
    """Totals computed in code: planned money out, deposits and the gap to the budget."""
    planned = sum(m.planned or 0 for m in event.money_lines if m.direction == "out")
    income = sum(m.planned or 0 for m in event.money_lines if m.direction == "in")
    summary = {"planned_out": format_amount(planned), "planned_in": format_amount(income),
               "budget_limit": format_amount(event.budget_limit) if event.budget_limit is not None else None,
               "tasks": len(event.tasks), "tasks_done": sum(t.status == "done" for t in event.tasks)}
    if event.budget_limit is not None:
        summary["difference"] = format_amount(event.budget_limit - planned)
        summary["status"] = "within_budget" if planned <= event.budget_limit else "over_budget"
    return summary
