"""Make plans fit the user's budget, with the arithmetic in code.

Two checks:
- check_budget_floor: before a template plan is built, compare the budget with the minimum the sourced
  prices allow (per-guest low end + fixed amounts). Below it, say so with numbers and options instead of
  producing a plan that cannot work.
- fit_schedule_to_budget: after the LLM writes a schedule, if code finds it over budget, send the exact
  overage and per-line costs back to a reviser (the LLM) for a few rounds. Each round is applied as typed
  edits and re-totalled in code. If it is still over, nothing is cut automatically: the largest lines are
  suggested for the user to decide.
"""
import copy
import logging
import math
import os
from pathlib import Path
from typing import Callable, List, Literal

from pydantic import BaseModel, Field

from modules.services.check_messages import say
from modules.services.event_ops import vnd
from modules.services.schedule_ops import (COST_COL, TABLE_NAMES, apply_updates, budget_check, plan_total,
                                           recompute_totals, unpriced_tasks)
from modules.services.template_planner import chosen_sub_events, get_template
from modules.services.trace_store import model_name, traced
from utils.vn_parsing import parse_vnd_amount, parse_budget_range

logger = logging.getLogger(__name__)

DEFAULT_ROUNDS = 2
MAX_ROUNDS = 5
# A cut of 70% or more on one line is more likely a made-up price than a real cheaper option.
IMPLAUSIBLE_CUT = 0.7


# ---------- floor ----------

def _floor_parts(template, sub_keys: set, guests: int | None) -> list:
    parts = []
    for m in template.money.lines:
        if m.sub_event is not None and m.sub_event not in sub_keys:
            continue
        if m.basis == "per_guest" and m.per_guest_low:
            parts.append({"title": m.title, "sub_event": m.sub_event, "basis": "per_guest",
                          "per_guest": m.per_guest_low,
                          "amount": guests * m.per_guest_low if guests else None, "source": m.source})
        elif m.basis == "fixed" and m.amount:
            parts.append({"title": m.title, "sub_event": m.sub_event, "basis": "fixed", "amount": m.amount,
                          "source": m.source})
    return parts


def check_budget_floor(template_id: str, *, guests: int | None, budget_text: str | None,
                       sub_events: List[str] | None = None, directory: Path | None = None) -> dict:
    """Is the budget at least the minimum that the template's sourced prices allow?

    Raises TemplateError for an unknown template or sub-event. Lines priced only as a share of the budget
    have no reference price, so they are named in not_covered: the real minimum is higher than the floor.
    """
    template = get_template(template_id, directory)
    chosen = chosen_sub_events(template, sub_events)
    keys = {s.key for s in chosen}
    parts = _floor_parts(template, keys, guests)
    not_covered = [m.title for m in template.money.lines
                   if m.basis == "share" and (m.sub_event is None or m.sub_event in keys)]
    result = {"status": None, "budget": budget_text, "budget_limit": None, "guests": guests, "floor": None,
              "shortfall": None, "left_for_other_lines": None, "parts": parts, "not_covered": not_covered,
              "options": [], "message": ""}

    def done(status, message):
        result.update(status=status, message=message)
        return result

    if not budget_text:
        return done("no_budget", "Chua co ngan sach nen chua kiem tra muc toi thieu.")
    rng = parse_budget_range(budget_text)
    if rng is None:
        return done("unreadable_budget", f"Khong doc duoc ngan sach '{budget_text}' thanh so tien.")
    limit = rng[1]
    result["budget_limit"] = limit
    if not parts:
        return done("no_reference_prices", f"Mau '{template.id}' chua co gia tham khao co nguon, "
                                           "nen chua tinh duoc muc toi thieu.")
    if any(p["basis"] == "per_guest" for p in parts) and not guests:
        return done("no_guest_count", "Can so khach de tinh muc toi thieu (co khoan tinh theo dau khach).")

    floor = sum(p["amount"] for p in parts)
    result["floor"] = floor
    covered = ", ".join(p["title"] for p in parts)
    scope = f"Muc toi thieu chi tinh: {covered}" + (
        f"; chua tinh: {', '.join(not_covered)}, nen muc that con cao hon." if not_covered else ".")
    if limit >= floor:
        result["left_for_other_lines"] = limit - floor
        return done("ok", f"Ngan sach {vnd(limit)} du muc toi thieu {vnd(floor)}, con {vnd(limit - floor)} "
                          f"cho cac khoan khac. {scope}")

    result["shortfall"] = floor - limit
    options = []
    per_guest = sum(p["per_guest"] for p in parts if p["basis"] == "per_guest")
    fixed = sum(p["amount"] for p in parts if p["basis"] == "fixed")
    if per_guest and guests:
        max_guests = math.floor((limit - fixed) / per_guest)
        if 1 <= max_guests < guests:
            options.append({"kind": "fewer_guests", "guests": max_guests,
                            "note": f"Toi da {max_guests} khach voi ngan sach nay."})
    optional = [s.key for s in chosen if s.optional]
    droppable = [k for k in optional if any(p["sub_event"] == k for p in parts)]
    if droppable:
        new_floor = sum(p["amount"] for p in parts if p["sub_event"] not in droppable)
        options.append({"kind": "drop_sub_events", "sub_events": droppable, "new_floor": new_floor,
                        "fits": new_floor <= limit,
                        "note": f"Bo {', '.join(droppable)}: muc toi thieu con {vnd(new_floor)}."})
    options.append({"kind": "raise_budget", "budget": floor, "note": f"Tang ngan sach len it nhat {vnd(floor)}."})
    result["options"] = options
    return done("too_low", f"Ngan sach {vnd(limit)} thap hon muc toi thieu {vnd(floor)} cho {guests} khach "
                           f"(thieu {vnd(floor - limit)}). {scope}")


# ---------- revise loop ----------

def _shaped(tables: dict) -> dict:
    return {name: recompute_totals(tables.get(name))[0] for name in TABLE_NAMES}


def budget_feedback(tables: dict, limit: float) -> dict:
    """What the reviser is told: exact limit, total, overage and every costed line, largest first."""
    tables = _shaped(tables)
    total = plan_total(tables)
    rows = []
    for name in TABLE_NAMES:
        for i, row in enumerate(tables[name][1:-1], start=1):
            cost = parse_vnd_amount(row[COST_COL])
            if cost is not None:
                rows.append({"table": name, "row_index": i, "task": row[0], "cost": cost,
                             "share_pct": round(cost / total * 100) if total else 0})
    rows.sort(key=lambda r: -r["cost"])
    return {"limit": limit, "total": total, "over_by": max(total - limit, 0), "rows": rows}


def _costs(tables: dict) -> dict:
    """(table, task) -> cost; the first row wins when a task name repeats."""
    out = {}
    for name in TABLE_NAMES:
        for row in tables[name][1:-1]:
            out.setdefault((name, row[0]), parse_vnd_amount(row[COST_COL]))
    return out


def _changes(before: dict, after: dict) -> list:
    old, new = _costs(before), _costs(after)
    changes = [{"table": t, "task": task, "old": cost, "new": new.get((t, task))}
               for (t, task), cost in old.items() if new.get((t, task)) != cost]
    changes += [{"table": t, "task": task, "old": None, "new": cost}
                for (t, task), cost in new.items() if (t, task) not in old]
    return changes


def _suggest_cuts(feedback: dict) -> list:
    picked, covered = [], 0.0
    for row in feedback["rows"]:
        if covered >= feedback["over_by"]:
            break
        picked.append(row)
        covered += row["cost"]
    return picked


def rounds_from_env() -> int:
    raw = os.getenv("PLANZ_BUDGET_ROUNDS")
    if raw is None:
        return DEFAULT_ROUNDS
    try:
        return min(max(int(raw), 0), MAX_ROUNDS)
    except ValueError:
        logger.warning("PLANZ_BUDGET_ROUNDS=%r is not an integer; using %s", raw, DEFAULT_ROUNDS)
        return DEFAULT_ROUNDS


def pricing_feedback(tables: dict, limit: float) -> dict:
    """What the pricer is told: exact limit, total, room left and the tasks with no cost."""
    tables = _shaped(tables)
    total = plan_total(tables)
    return {"limit": limit, "total": total, "room": max(limit - total, 0), "unpriced": unpriced_tasks(tables),
            "rows": budget_feedback(tables, limit)["rows"]}


def _row_costs(tables: dict) -> dict:
    return {(name, i): parse_vnd_amount(row[COST_COL]) or 0.0
            for name in TABLE_NAMES for i, row in enumerate(tables[name][1:-1], start=1)}


def _price_round(tables: dict, limit: float, price: Callable[[dict, dict], list], report: dict,
                 trace_subject: str | None, split: bool = False) -> dict:
    """One round for a plan far under budget. Kept only if it raises the total, stays within the limit,
    lowers no line and keeps every row; otherwise the plan is returned unchanged with the reason.

    split: most tasks are at 0 but the total is near the budget, so the money sits on a few lump-sum rows.
    Lowering a line is then allowed, and the round must leave fewer tasks at 0 instead of raising the total.
    """
    feedback = {**pricing_feedback(tables, limit), "split": split}
    try:
        with traced("schedule", "budget_price", feedback, subject_id=trace_subject,
                    model=getattr(price, "model", None), prompt=getattr(price, "prompt", None)) as span:
            updates = price(copy.deepcopy(tables), feedback) or []
            bad_ops = [u for u in updates if (u.get("operation") if isinstance(u, dict) else None) != "update"]
            new_tables, problems = apply_updates(tables, [u for u in updates if u not in bad_ops])
            before, after = _row_costs(tables), _row_costs(new_tables)
            new_total = plan_total(new_tables)
            fewer_unpriced = len(unpriced_tasks(new_tables)) < len(feedback["unpriced"])
            why = ("it changed rows other than by updating them" if bad_ops or before.keys() != after.keys()
                   else "it lowered a line" if not split and any(after[k] < before[k] for k in before)
                   else f"it went over the budget ({vnd(new_total)} > {vnd(limit)})" if new_total > limit
                   else "it priced no task that had no cost" if split and not fewer_unpriced
                   else "it did not raise the total" if not split and new_total <= feedback["total"] else None)
            span.output = {"edits": updates, "problems": problems, "total_after": new_total}
            span.check("raised_total_within_budget", why is None)
    except Exception as e:
        logger.error("Budget pricing round failed: %s", e)
        report["problems"].append(f"pricing: model failed ({type(e).__name__}: {e}); plan kept as is")
        return tables
    report["rounds"].append({"round": 1, "kind": "price", "total_before": feedback["total"], "total_after": new_total,
                             "edits": len(updates), "accepted": why is None, "problems": problems,
                             "trace_id": span.id})
    if why:
        report["problems"].append(f"pricing round discarded: {why}")
        return tables
    return new_tables


def fit_schedule_to_budget(tables: dict, budget_text: str | None, revise: Callable[[dict, dict], list],
                           max_rounds: int | None = None, trace_subject: str | None = None,
                           price_missing: Callable[[dict, dict], list] | None = None,
                           lang: str | None = None) -> tuple[dict, dict]:
    """Ask the reviser to bring an over-budget schedule within budget; every total is computed here.

    revise(tables, feedback) returns typed edits (see schedule_ops.apply_updates). A round is kept only
    if it lowers the total. A plan far under budget (budget_check warning), or one with most tasks
    at 0, gets one round from price_missing, if given, to price the tasks left at 0. Returns (tables, report).
    """
    max_rounds = rounds_from_env() if max_rounds is None else max_rounds
    original = _shaped(tables)
    tables = copy.deepcopy(original)
    check = budget_check(budget_text, tables, lang)
    report = {"status": check["status"], "rounds": [], "changes": [], "price_warnings": [], "suggestions": [],
              "problems": [], "budget_check": check, "message": check["note"]}
    far_under = check.get("warning") == "far_under_budget"
    if (far_under or check.get("many_unpriced")) and price_missing is not None:
        priced = _price_round(tables, parse_budget_range(budget_text)[1], price_missing, report, trace_subject,
                              split=not far_under)
        if priced is not tables:
            report["changes"] = _changes(original, priced)
            check = budget_check(budget_text, priced, lang)
            report.update(status="priced_after_revision", budget_check=check,
                          message=say("priced", lang, "vi_ascii", total=vnd(plan_total(priced))) + check["note"])
        else:
            report["message"] = check["note"] + (" " + report["problems"][-1] if report["problems"] else "")
        return priced, report
    if check["status"] != "over_budget":
        return tables, report

    limit = parse_budget_range(budget_text)[1]
    for n in range(1, max_rounds + 1):
        feedback = budget_feedback(tables, limit)
        try:
            with traced("schedule", "budget_revise", feedback, subject_id=trace_subject,
                        model=getattr(revise, "model", None), prompt=getattr(revise, "prompt", None)) as span:
                updates = revise(copy.deepcopy(tables), feedback) or []
                new_tables, problems = apply_updates(tables, updates)
                new_total = plan_total(new_tables)
                accepted = new_total < feedback["total"]
                span.output = {"edits": updates, "problems": problems, "total_after": new_total}
                span.check("lowered_total", accepted)
                span.check("within_budget", new_total <= limit)
        except Exception as e:
            logger.error("Budget revision round %s failed: %s", n, e)
            report["problems"].append(f"round {n}: reviser failed ({type(e).__name__}: {e}); plan kept as is")
            break
        report["rounds"].append({"round": n, "total_before": feedback["total"], "total_after": new_total,
                                 "edits": len(updates), "accepted": accepted, "problems": problems,
                                 "trace_id": span.id})
        if not accepted:
            report["problems"].append(f"round {n}: the revision did not lower the total, discarded")
            break
        tables = new_tables
        if new_total <= limit:
            break

    report["changes"] = _changes(original, tables)
    report["price_warnings"] = [
        {**c, "note": say("cut_warning", lang, "vi_ascii")} for c in report["changes"]
        if c["old"] and c["new"] is not None and c["new"] <= c["old"] * (1 - IMPLAUSIBLE_CUT)]
    check = budget_check(budget_text, tables, lang)
    report["budget_check"] = check
    kept = sum(r["accepted"] for r in report["rounds"])
    if check["status"] == "within_budget":
        report["status"] = "within_after_revision"
        report["message"] = say("adjusted", lang, "vi_ascii", kept=kept, total=vnd(plan_total(tables)), limit=vnd(limit))
        if report["price_warnings"]:
            report["message"] += say("check_cuts", lang, "vi_ascii", n=len(report["price_warnings"]))
    else:
        feedback = budget_feedback(tables, limit)
        report["status"] = "over_after_revision"
        report["suggestions"] = _suggest_cuts(feedback)
        report["message"] = say("still_over", lang, "vi_ascii", over=vnd(feedback["over_by"]), kept=kept,
                                items=", ".join(f"{s['task']} ({vnd(s['cost'])})" for s in report["suggestions"]))
    return tables, report


# ---------- LLM reviser ----------

class RevisionEdit(BaseModel):
    # No insert: a budget revision may only lower or remove existing lines.
    operation: Literal["update", "delete"]
    table: Literal["before_event_day", "on_event_day", "after_event_day"]
    row_index: int = Field(description="Index shown in [brackets]; never the header [0] or the Total row.")
    new_values: List[str] = Field(default_factory=list,
                                  description="['Task', 'Effort', 'Deadline', 'Cost'] for update; empty for delete.")
    reason: str = Field(description="Why this cut is realistic, in the user's language.")


class BudgetRevision(BaseModel):
    edits: List[RevisionEdit]


BUDGET_REVISION_PROMPT = """You are revising an event schedule that is over the user's fixed budget.
The numbers below were computed in code and are exact; do not recompute or question them.

Budget (fixed, never change it): {limit}
Planned total: {total}
Over by: {over_by}

Largest costs:
{rows}

Schedule (row index in [brackets]):
Before the event day:
{before_event_day}
On the event day:
{on_event_day}
After the event day:
{after_event_day}

Return edits that lower the total by at least {over_by}:
- Prefer dropping nice-to-have tasks or choosing a cheaper realistic option for the largest lines.
- Do not set a price below what that service realistically costs; if the budget cannot cover the essentials,
  cut what you can and say so in the reason.
- Use 'update' with all four values ['Task', 'Effort', 'Deadline', 'Cost'] or 'delete'. Costs are plain numbers.
- Never edit row [0] or the Total row, and never add tasks.
"""


def _numbered(table) -> str:
    return "\n".join(f"[{i}] {row}" for i, row in enumerate(table or []))


def llm_reviser(llm) -> Callable[[dict, dict], list]:
    """A reviser for fit_schedule_to_budget backed by a chat model with structured output."""
    from langchain_core.prompts import ChatPromptTemplate
    chain = ChatPromptTemplate.from_messages([("system", BUDGET_REVISION_PROMPT)]) | \
        llm.with_structured_output(BudgetRevision)

    def revise(tables: dict, feedback: dict) -> list:
        rows = "\n".join(f"- {r['task']} ({r['table']} [{r['row_index']}]): {vnd(r['cost'])}, {r['share_pct']}%"
                         for r in feedback["rows"][:10])
        split = feedback.get("split")
        situation = ("Most tasks have no cost while a few rows hold almost the whole budget, so those rows are "
                     "probably lump sums for several tasks." if split else
                     "It uses only a small part of the user's budget. Usually some tasks were left at 0 or priced "
                     "far too low.")
        lowering = ("You may lower a lump-sum row by the amount you move onto the tasks it covered; do not lower "
                    "any other price." if split else "Raise a price only if it is clearly unrealistic; never "
                    "lower one.")
        result = chain.invoke({"situation": situation, "lowering": lowering, "limit": vnd(feedback["limit"]), "total": vnd(feedback["total"]),
                               "over_by": vnd(feedback["over_by"]), "rows": rows,
                               **{name: _numbered(tables.get(name)) for name in TABLE_NAMES}})
        for e in result.edits:
            logger.info("Budget edit %s %s[%s]: %s", e.operation, e.table, e.row_index, e.reason)
        return [e.model_dump(exclude={"reason"}) for e in result.edits]
    revise.model = model_name(llm)
    revise.prompt = BUDGET_REVISION_PROMPT
    return revise


# ---------- LLM pricer (plan far under budget) ----------

class PricingEdit(BaseModel):
    # Update only: pricing fills in or raises costs; it never adds, removes or cheapens a line.
    operation: Literal["update"] = "update"
    table: Literal["before_event_day", "on_event_day", "after_event_day"]
    row_index: int = Field(description="Index shown in [brackets]; never the header [0] or the Total row.")
    new_values: List[str] = Field(description="['Task', 'Effort', 'Deadline', 'Cost'], all four.")
    reason: str = Field(description="Where this price comes from, in the user's language.")


class BudgetPricing(BaseModel):
    edits: List[PricingEdit]


BUDGET_PRICING_PROMPT = """You are checking the prices in an event schedule. {situation}
The numbers below were computed in code.

Budget (fixed): {limit}
Planned total: {total}
Room left: {room}

Tasks with no cost:
{unpriced}

Schedule (row index in [brackets]):
Before the event day:
{before_event_day}
On the event day:
{on_event_day}
After the event day:
{after_event_day}

Return 'update' edits with all four values ['Task', 'Effort', 'Deadline', 'Cost']:
- Give each task that really costs money a realistic market price for this event, place and guest count.
- Leave a task at 0 when it truly costs nothing (a family meeting, sending invitations by message).
- {lowering}
- The new total must stay within the budget. Spending the whole budget is not a goal.
- Costs are plain numbers in the budget's currency. Keep task names and deadlines as they are.
"""


def llm_pricer(llm) -> Callable[[dict, dict], list]:
    """A pricer for fit_schedule_to_budget(price_missing=...) backed by a chat model."""
    from langchain_core.prompts import ChatPromptTemplate
    chain = ChatPromptTemplate.from_messages([("system", BUDGET_PRICING_PROMPT)]) | \
        llm.with_structured_output(BudgetPricing)

    def price(tables: dict, feedback: dict) -> list:
        unpriced = "\n".join(f"- {r['task']} ({r['table']} [{r['row_index']}])" for r in feedback["unpriced"]) or "(none)"
        split = feedback.get("split")
        situation = ("Most tasks have no cost while a few rows hold almost the whole budget, so those rows are "
                     "probably lump sums for several tasks." if split else
                     "It uses only a small part of the user's budget. Usually some tasks were left at 0 or priced "
                     "far too low.")
        lowering = ("You may lower a lump-sum row by the amount you move onto the tasks it covered; do not lower "
                    "any other price." if split else "Raise a price only if it is clearly unrealistic; never "
                    "lower one.")
        result = chain.invoke({"situation": situation, "lowering": lowering, "limit": vnd(feedback["limit"]), "total": vnd(feedback["total"]),
                               "room": vnd(feedback["room"]), "unpriced": unpriced,
                               **{name: _numbered(tables.get(name)) for name in TABLE_NAMES}})
        for e in result.edits:
            logger.info("Pricing edit %s[%s]: %s", e.table, e.row_index, e.reason)
        return [e.model_dump(exclude={"reason"}) for e in result.edits]
    price.model = model_name(llm)
    price.prompt = BUDGET_PRICING_PROMPT
    return price
