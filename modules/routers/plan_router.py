"""Template-first planning and tracking: dates, templates, events, the command bar and questions.

Flow: parse the user's date text into candidates -> the user picks one -> create the event from a
template -> track it. Writes come from the UI (/ops, applied at once) or the command bar (/commands,
proposed, then confirmed). Rules and typed queries run in code; the LLM is only a fallback for text
they miss, and it sees one event at a time.
"""
import logging
import os
from datetime import date
from typing import Any, Dict, List, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, ValidationError

from modules.services import auth, limits
from modules.services.budget_fit import check_budget_floor
from modules.services.command_bar import interpret
from modules.services.event_model import ActivityEntry, new_id
from modules.services.event_ops import OpError, apply_ops
from modules.services.event_queries import ask, looks_like_question, typed_answer
from modules.services.reminders import LogSender, ReminderOutbox, digest, reminders_for, run_reminders
from modules.services.state_store import EventStore, ProposalStore
from modules.services.trace_store import default_store
from modules.services.template_planner import (TemplateError, build_event, event_summary, first_birthday_options,
                                               load_templates, shift_event_date)
from utils.vn_dates import parse_event_dates

logger = logging.getLogger(__name__)
# With PLANZ_AUTH_MODE on, every route here needs a valid token, and an event can only be read or changed
# with a token whose workspace_id is the event's workspace.
plan_router = APIRouter(dependencies=[Depends(auth.token_claims)])
event_store = EventStore()
proposal_store = ProposalStore()


# Size limits on what a user can type (modules/services/limits.py); too long is a 422.
_TEXT = dict(max_length=limits.MAX_MESSAGE_CHARS)
_SHORT = dict(max_length=limits.MAX_TITLE_CHARS)
_NAME = dict(max_length=limits.MAX_ID_CHARS)


class DateParseRequest(BaseModel):
    text: str = Field(..., **_TEXT)
    today: date | None = None  # for tests and for clients in another time zone


class BirthDateRequest(BaseModel):
    birth_date: date


class CreateEventRequest(BaseModel):
    template_id: str = Field(..., **_NAME)
    date: date  # a solar date the user confirmed, e.g. picked from /dates/parse
    date_read_as: Literal["solar", "lunar"] = "solar"
    title: str | None = Field(None, **_SHORT)
    guests: int | None = None
    budget: str | None = Field(None, **_SHORT)  # kept as the user wrote it ("15-20tr"); parsed in code
    workspace_id: str = Field("default", **_NAME)
    sub_events: List[str] | None = None  # None = template defaults
    accept_low_budget: bool = False  # create anyway when the budget is below the template's floor


class BudgetCheckRequest(BaseModel):
    template_id: str = Field(..., **_NAME)
    guests: int | None = None
    budget: str | None = Field(None, **_SHORT)
    sub_events: List[str] | None = None


class ShiftDateRequest(BaseModel):
    new_date: date
    actor: str | None = Field(None, **_NAME)
    preview: bool = False  # show what would move, save nothing
    expected_version: int | None = None  # refuse if the event changed since the user looked at it


class CommandRequest(BaseModel):
    text: str = Field(..., **_TEXT)
    actor: str | None = Field(None, **_NAME)
    today: date | None = None


class AskRequest(BaseModel):
    question: str = Field(..., **_TEXT)
    today: date | None = None


class OpsRequest(BaseModel):
    ops: List[Dict[str, Any]] = Field(..., max_length=limits.MAX_OPS)
    text: str | None = Field(None, **_TEXT)  # what the user did, for the activity log
    actor: str | None = Field(None, **_NAME)


class ConfirmRequest(BaseModel):
    actor: str | None = Field(None, **_NAME)


def _event_response(event, **extra) -> dict:
    return {"event": event.model_dump(mode="json"), "summary": event_summary(event), **extra}


def _trace_outcome(proposal: dict, outcome: str, note: str | None = None) -> None:
    """What the user did with a proposal is the most useful label a trace gets; never fail the request on it."""
    try:
        default_store().set_outcome(proposal["option"].get("trace_id"), outcome, note)
    except Exception as e:
        logger.error("Trace outcome not saved for proposal %s: %s", proposal.get("id"), e)


def _load_or_404(event_id: str, claims=None):
    event = event_store.load(event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No event with id '{event_id}'")
    auth.check_scope(claims, workspace_id=event.workspace_id)
    return event


@plan_router.get("/templates")
def list_templates():
    return {"data": [{"id": t.id, "name": t.name, "version": t.version, "event_type": t.event_type,
                      "region": t.region, "reviewed": t.reviewed, "notes": t.notes,
                      "sub_events": [s.model_dump() for s in t.sub_events], "sources": t.sources}
                     for t in load_templates().values()]}


@plan_router.post("/dates/parse")
def parse_dates(data: DateParseRequest):
    """Candidates only: when the text is not marked lunar or solar, both readings come back."""
    return {"data": parse_event_dates(data.text, data.today)}


@plan_router.post("/dates/thoi-noi")
def thoi_noi_dates(data: BirthDateRequest):
    return {"data": first_birthday_options(data.birth_date)}


@plan_router.post("/budget/check")
def budget_floor(data: BudgetCheckRequest):
    """Before planning: is the budget at least what the template's sourced prices allow?"""
    try:
        return {"data": check_budget_floor(data.template_id, guests=data.guests, budget_text=data.budget,
                                           sub_events=data.sub_events)}
    except TemplateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@plan_router.post("/events", status_code=status.HTTP_201_CREATED)
def create_event(data: CreateEventRequest, claims=Depends(auth.token_claims)):
    """A budget below the floor is refused with the numbers and options, unless accept_low_budget is set."""
    auth.check_scope(claims, workspace_id=data.workspace_id)
    try:
        floor = check_budget_floor(data.template_id, guests=data.guests, budget_text=data.budget,
                                   sub_events=data.sub_events)
        if floor["status"] == "too_low" and not data.accept_low_budget:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=floor)
        event = build_event(data.template_id, data.date, title=data.title, guests=data.guests,
                            budget_text=data.budget, workspace_id=data.workspace_id,
                            date_read_as=data.date_read_as, sub_events=data.sub_events)
    except TemplateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if floor["status"] == "too_low":
        event.warnings.insert(0, floor["message"] + " Nguoi dung van chon lap ke hoach.")
    event_store.save(event)
    return _event_response(event, budget_floor=floor)


@plan_router.get("/events/{event_id}")
def get_event(event_id: str, claims=Depends(auth.token_claims)):
    return _event_response(_load_or_404(event_id, claims))


@plan_router.get("/workspaces/{workspace_id}/events")
def list_events(workspace_id: str, claims=Depends(auth.token_claims)):
    auth.check_scope(claims, workspace_id=workspace_id)
    return {"data": [{"id": e.id, "title": e.title, "date": e.date.isoformat(), "event_type": e.event_type,
                      "summary": event_summary(e)} for e in event_store.list(workspace_id)]}


@plan_router.post("/events/{event_id}/shift-date")
def shift_date(event_id: str, data: ShiftDateRequest, claims=Depends(auth.token_claims)):
    event = _load_or_404(event_id, claims)
    if data.expected_version is not None and data.expected_version != event.version:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"The event is at version {event.version}, not {data.expected_version}; "
                                   "reload it and check the new dates again.")
    if data.preview:
        result = shift_event_date(event.model_copy(deep=True), data.new_date)
        return _event_response(event, preview=True, changes=result["changes"],
                               vendors_to_call=result["vendors_to_call"], note=result["note"])
    result = shift_event_date(event, data.new_date)
    event.version += 1
    event.activity.append(ActivityEntry(actor=data.actor, source="user", text=result["note"],
                                        changes=[f"{c['title']}: {c['old']} -> {c['new']}" for c in result["changes"]]))
    event_store.save(result["event"])
    return _event_response(result["event"], changes=result["changes"],
                           vendors_to_call=result["vendors_to_call"], note=result["note"])


@plan_router.get("/events/{event_id}/reminders")
def event_reminders(event_id: str, today: date | None = None, claims=Depends(auth.token_claims)):
    """Reminders that would go out on that day (D-7, D-3, D-1, D-0), without sending anything."""
    return {"data": reminders_for(_load_or_404(event_id, claims), today or date.today())}


@plan_router.get("/events/{event_id}/digest")
def event_digest(event_id: str, today: date | None = None, owner: str | None = None, claims=Depends(auth.token_claims)):
    return {"data": digest(_load_or_404(event_id, claims), today or date.today(), owner)}


async def _jobs_operator(request: Request):
    """The switch first, so a server that has it off answers 404; then the admin token: the job reads the
    events of every workspace, so a user's token for one workspace must not start it."""
    if os.getenv("PLANZ_JOBS_API") != "1":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return await auth.admin_claims(request)


@plan_router.post("/reminders/run", dependencies=[Depends(_jobs_operator)])
def run_reminder_job(today: date | None = None):
    """For a scheduler (cron) to call once or more a day; sends each reminder once. Off unless
    PLANZ_JOBS_API=1; with auth on the scheduler sends a token with scope "admin" (a fresh one per run:
    python -m modules.services.auth --scope admin --ttl 300). The only channel today is the log."""
    events = event_store.list_all()
    return {"data": run_reminders(events, today or date.today(), ReminderOutbox(), LogSender())}


@plan_router.post("/events/{event_id}/ops")
def apply_event_ops(event_id: str, data: OpsRequest, claims=Depends(auth.token_claims)):
    """Direct typed writes from the UI (tick a task, edit an amount). The click is the confirmation."""
    event = _load_or_404(event_id, claims)
    try:
        event, changes = apply_ops(event, data.ops, text=data.text or "UI edit", actor=data.actor, source="user")
    except ValidationError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=e.errors(include_url=False))
    except OpError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    event_store.save(event)
    return _event_response(event, changes=changes)


@plan_router.post("/events/{event_id}/ask", dependencies=[Depends(limits.rate_limited)])
def ask_event(event_id: str, data: AskRequest, claims=Depends(auth.token_claims)):
    return {"data": ask(_load_or_404(event_id, claims), data.question, today=data.today)}


@plan_router.post("/events/{event_id}/commands", dependencies=[Depends(limits.rate_limited)])
def command(event_id: str, data: CommandRequest, claims=Depends(auth.token_claims)):
    """One box for updates and questions. Updates come back as proposals; nothing is saved until confirmed."""
    event = _load_or_404(event_id, claims)
    today = data.today or date.today()
    if looks_like_question(data.text) and (data.text.strip().endswith("?") or typed_answer(event, data.text, today)):
        return {"status": "answer", **ask(event, data.text, today=today)}

    result = interpret(event, data.text, today=today)
    if result["status"] == "not_understood" and looks_like_question(data.text):
        return {"status": "answer", **ask(event, data.text, today=today)}
    for option in result["options"]:
        option["proposal_id"] = new_id()
        proposal_store.add(option["proposal_id"], event.id, event.version, data.text, option)
    return result


@plan_router.post("/events/{event_id}/proposals/{proposal_id}/confirm")
def confirm_proposal(event_id: str, proposal_id: str, data: ConfirmRequest | None = None,
                     claims=Depends(auth.token_claims)):
    proposal = proposal_store.get(proposal_id)
    if proposal is None or proposal["event_id"] != event_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No proposal '{proposal_id}' for this event")
    if proposal["status"] != "pending":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"Proposal is {proposal['status']}; send the update again.")
    event = _load_or_404(event_id, claims)
    if event.version != proposal["event_version"]:
        proposal_store.set_status(proposal_id, "stale")
        _trace_outcome(proposal, "stale")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="The event changed after this proposal was made; send the update again.")
    try:
        event, changes = apply_ops(event, proposal["option"]["ops"], text=proposal["text"],
                                   actor=data.actor if data else None, source="command")
    except (OpError, ValidationError) as e:
        proposal_store.set_status(proposal_id, "failed")
        _trace_outcome(proposal, "failed", str(e).splitlines()[0])
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e).splitlines()[0])
    event_store.save(event)
    proposal_store.set_status(proposal_id, "confirmed")
    _trace_outcome(proposal, "confirmed", proposal["option"].get("label"))
    proposal_store.close_siblings(proposal_id, event_id, proposal["text"])
    return _event_response(event, changes=changes)


@plan_router.post("/events/{event_id}/proposals/{proposal_id}/reject")
def reject_proposal(event_id: str, proposal_id: str, claims=Depends(auth.token_claims)):
    proposal = proposal_store.get(proposal_id)
    if proposal is None or proposal["event_id"] != event_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No proposal '{proposal_id}' for this event")
    if claims is not None:  # the event is loaded only to check that the token is for its workspace
        _load_or_404(event_id, claims)
    proposal_store.set_status(proposal_id, "rejected")
    _trace_outcome(proposal, "rejected", proposal["option"].get("label"))
    return {"status": "rejected"}
