"""Share links (made by the event owner) and the pages people open from them, with no account.

Every write from a link goes through apply_ops, so it is validated, bumps the event version and appears in
the activity log as 'share_link' with the link's label and the name the person gave.
"""
import logging
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from modules.services import auth
from modules.services.event_ops import OpError, apply_ops
from modules.services.share_links import ShareLinkStore, claimable, guest_view
from modules.services.state_store import EventStore

logger = logging.getLogger(__name__)
share_router = APIRouter()
event_store = EventStore()
link_store = ShareLinkStore()


class CreateLinkRequest(BaseModel):
    label: str = Field(min_length=1, max_length=80)  # who it is for: "Nha gai", "Doi tinh nguyen"
    role: Literal["viewer", "helper"] = "helper"
    include_money: bool = False
    expires_on: date | None = None  # default: two weeks after the event


class ClaimRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)  # the person's own name, shown as the task owner


class GuestStatusRequest(BaseModel):
    status: Literal["todo", "doing", "done"]


def _event_or_404(event_id: str):
    event = event_store.load(event_id)
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No event with id '{event_id}'")
    return event


def _owned_event(event_id: str, claims):
    """The owner's routes: with PLANZ_AUTH_MODE on, the token must be for the event's workspace.
    The /s/{token} pages below stay open: the link itself is what the guest holds."""
    event = _event_or_404(event_id)
    auth.check_scope(claims, workspace_id=event.workspace_id)
    return event


def _link_or_404(token: str):
    link = link_store.resolve(token)
    if link is None:  # unknown, revoked and expired look the same from outside
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This link does not work any more.")
    return link, _event_or_404(link["event_id"])


def _task_or_404(event, task_id: str):
    task = next((t for t in event.tasks if t.id == task_id), None)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No task '{task_id}' in this event")
    return task


@share_router.post("/events/{event_id}/share-links", status_code=status.HTTP_201_CREATED)
def create_link(event_id: str, data: CreateLinkRequest, claims=Depends(auth.token_claims)):
    event = _owned_event(event_id, claims)
    link, token = link_store.create(event.id, label=data.label, role=data.role, include_money=data.include_money,
                                    event_date=event.date, expires_on=data.expires_on)
    # The token is returned once; only its hash is stored.
    return {"link": link, "token": token, "path": f"/s/{token}"}


@share_router.get("/events/{event_id}/share-links")
def list_links(event_id: str, claims=Depends(auth.token_claims)):
    _owned_event(event_id, claims)
    return {"data": link_store.list(event_id)}


@share_router.delete("/events/{event_id}/share-links/{link_id}")
def revoke_link(event_id: str, link_id: str, claims=Depends(auth.token_claims)):
    if claims is not None:  # today an unknown event answers "No active link"; keep that when auth is off
        _owned_event(event_id, claims)
    if not link_store.revoke(event_id, link_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No active link '{link_id}'")
    return {"status": "revoked"}


@share_router.get("/s/{token}")
def open_link(token: str):
    link, event = _link_or_404(token)
    return {"data": guest_view(event, link)}


def _guest_write(link, event, ops, text, name=None):
    actor = f"{link['label']} (link)" + (f": {name}" if name else "")
    try:
        event, changes = apply_ops(event, ops, text=text, actor=actor, source="share_link")
    except OpError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    event_store.save(event)
    return {"data": guest_view(event, link), "changes": changes}


@share_router.post("/s/{token}/tasks/{task_id}/claim")
def claim_task(token: str, task_id: str, data: ClaimRequest):
    link, event = _link_or_404(token)
    if link["role"] != "helper":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This link can only view the plan.")
    task = _task_or_404(event, task_id)
    if task.owner and task.owner.link_id == link["id"] and task.owner.name == data.name:
        return {"data": guest_view(event, link), "changes": []}
    if not claimable(task):
        who = task.owner.name if task.owner else "nobody"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail=f"'{task.title}' is already taken by {who} or closed.")
    op = {"op": "assign_task", "task_id": task.id, "owner_name": data.name, "owner_kind": "guest_link",
          "link_id": link["id"]}
    return _guest_write(link, event, [op], f"{data.name} nhan viec '{task.title}'", data.name)


@share_router.post("/s/{token}/tasks/{task_id}/status")
def set_status(token: str, task_id: str, data: GuestStatusRequest):
    link, event = _link_or_404(token)
    task = _task_or_404(event, task_id)
    if link["role"] != "helper" or not (task.owner and task.owner.link_id == link["id"]):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Only the person who took this task through this link can change it.")
    op = {"op": "set_task_status", "task_id": task.id, "status": data.status}
    return _guest_write(link, event, [op], f"{task.owner.name}: '{task.title}' -> {data.status}", task.owner.name)
