"""Read and label traces for the weekly error analysis.

Off unless PLANZ_TRACE_ADMIN=1: traces hold user text and event data of every project. When auth is on
(PLANZ_AUTH_MODE) the caller also needs a token with scope "admin": a user's token for one project does not
open them. With auth off the switch is the only guard, so turn it on only where the API is not public.
Loop: GET /traces/sample -> read each trace -> POST /traces/{id}/review with a short failure_type
('ok' if nothing is wrong) -> GET /traces/failure-types -> add a failure-set case or a code check for the top types.
"""
import os

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from modules.services import auth
from modules.services.trace_store import RATINGS, default_feedback_store, default_store


async def _operator(request: Request):
    """The switch first, so a server that has it off answers 404 to everyone; then the admin token."""
    if os.getenv("PLANZ_TRACE_ADMIN") != "1":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return await auth.admin_claims(request)


trace_router = APIRouter(dependencies=[Depends(_operator)])


def _store():
    store = default_store()
    if not store.enabled:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"Traces are disabled: {store.disabled_reason}")
    return store


class ReviewRequest(BaseModel):
    failure_type: str
    note: str | None = None


@trace_router.get("/traces")
def list_traces(workflow: str | None = None, outcome: str | None = None, status_: str | None = Query(None, alias="status"),
                reviewed: bool | None = None, limit: int = Query(50, ge=1, le=500)):
    return {"data": _store().list(workflow=workflow, outcome=outcome, status=status_, reviewed=reviewed, limit=limit)}


@trace_router.get("/traces/sample")
def sample_traces(n: int = Query(30, ge=1, le=200), workflow: str | None = None):
    return {"data": _store().sample(n, workflow=workflow)}


@trace_router.get("/traces/failure-types")
def failure_types(workflow: str | None = None):
    return {"data": _store().failure_counts(workflow)}


@trace_router.get("/traces/usage")
def usage(days: int = Query(7, ge=1, le=3650)):
    """Model calls, tokens and estimated cost per workflow and model (prices: PLANZ_LLM_PRICES)."""
    return {"data": _store().usage(days)}


@trace_router.get("/traces/feedback")
def list_feedback(rating: str | None = None, conversation_id: str | None = None,
                  limit: int = Query(50, ge=1, le=500)):
    """What users said about chat answers (POST /chat/feedback), newest first."""
    if rating is not None and rating not in RATINGS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"rating must be one of {RATINGS}")
    store = default_feedback_store()
    return {"data": store.list(rating=rating, conversation_id=conversation_id, limit=limit), "counts": store.counts()}


@trace_router.get("/traces/{trace_id}")
def get_trace(trace_id: int):
    trace = _store().get(trace_id)
    if trace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No trace {trace_id}")
    return {"data": trace}


@trace_router.post("/traces/{trace_id}/review")
def review_trace(trace_id: int, data: ReviewRequest):
    try:
        found = _store().review(trace_id, data.failure_type, data.note)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No trace {trace_id}")
    return {"data": _store().get(trace_id)}
