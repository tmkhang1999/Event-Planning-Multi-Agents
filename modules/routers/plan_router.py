"""Template-first planning: dates, templates and events. Plain code, no LLM calls.

Flow: parse the user's date text into candidates -> the user picks one -> create the event from a
template -> track it; a date change goes through /shift-date so every due date moves together.
"""
import logging
from datetime import date
from typing import List, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from modules.services.state_store import EventStore
from modules.services.template_planner import (TemplateError, build_event, event_summary, first_birthday_options,
                                               load_templates, shift_event_date)
from utils.vn_dates import parse_event_dates

logger = logging.getLogger(__name__)
plan_router = APIRouter()
event_store = EventStore()


class DateParseRequest(BaseModel):
    text: str
    today: date | None = None  # for tests and for clients in another time zone


class BirthDateRequest(BaseModel):
    birth_date: date


class CreateEventRequest(BaseModel):
    template_id: str
    date: date  # a solar date the user confirmed, e.g. picked from /dates/parse
    date_read_as: Literal["solar", "lunar"] = "solar"
    title: str | None = None
    guests: int | None = None
    budget: str | None = None  # kept as the user wrote it ("15-20tr"); parsed in code
    workspace_id: str = "default"
    sub_events: List[str] | None = None  # None = template defaults


class ShiftDateRequest(BaseModel):
    new_date: date


def _event_response(event, **extra) -> dict:
    return {"event": event.model_dump(mode="json"), "summary": event_summary(event), **extra}


def _load_or_404(event_id: str):
    event = event_store.load(event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No event with id '{event_id}'")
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


@plan_router.post("/events", status_code=status.HTTP_201_CREATED)
def create_event(data: CreateEventRequest):
    try:
        event = build_event(data.template_id, data.date, title=data.title, guests=data.guests,
                            budget_text=data.budget, workspace_id=data.workspace_id,
                            date_read_as=data.date_read_as, sub_events=data.sub_events)
    except TemplateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    event_store.save(event)
    return _event_response(event)


@plan_router.get("/events/{event_id}")
def get_event(event_id: str):
    return _event_response(_load_or_404(event_id))


@plan_router.get("/workspaces/{workspace_id}/events")
def list_events(workspace_id: str):
    return {"data": [{"id": e.id, "title": e.title, "date": e.date.isoformat(), "event_type": e.event_type,
                      "summary": event_summary(e)} for e in event_store.list(workspace_id)]}


@plan_router.post("/events/{event_id}/shift-date")
def shift_date(event_id: str, data: ShiftDateRequest):
    event = _load_or_404(event_id)
    result = shift_event_date(event, data.new_date)
    event_store.save(result["event"])
    return _event_response(result["event"], changes=result["changes"],
                           vendors_to_call=result["vendors_to_call"], note=result["note"])
