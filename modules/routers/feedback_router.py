"""Thumbs up or down on a chat answer.

/chat returns conversation_id and trace_id; the client sends them back here with the rating. The rows are
read with GET /traces/feedback (PLANZ_TRACE_ADMIN=1) next to the traces, during the weekly error analysis.
"""
import logging
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from modules.services import auth, limits
from modules.services.trace_store import default_feedback_store, default_store

logger = logging.getLogger(__name__)
feedback_router = APIRouter()


class FeedbackRequest(BaseModel):
    conversation_id: str | None = Field(None, max_length=limits.MAX_ID_CHARS)
    trace_id: int | None = None
    rating: Literal["up", "down"]
    comment: str | None = Field(None, max_length=limits.MAX_MESSAGE_CHARS)
    # The same ids as the /chat request; with PLANZ_AUTH_MODE on they must match the token.
    project_id: str | None = Field(None, max_length=limits.MAX_ID_CHARS)
    user_id: int | None = None


def _own_trace_id(data: FeedbackRequest) -> int | None:
    """The trace id, unless that trace is an answer given to another project or user: a rating must not be
    attached to someone else's answer by sending its number (trace ids count up, so they can be guessed).
    A trace that no longer exists (cleaned up, traces off) cannot be checked and is kept as sent. Chat traces
    written before conversations were keyed by owner are not recognised either; the rating is then saved
    under the conversation id alone."""
    if data.trace_id is None:
        return None
    try:
        trace = default_store().get(data.trace_id)
    except Exception as e:
        logger.error("Trace %s not read, feedback saved without it: %s: %s", data.trace_id, type(e).__name__, e)
        return None
    if trace is None or auth.owns_conversation_key(trace.get("subject_id"), data.project_id, data.user_id):
        return data.trace_id
    logger.warning("Feedback names trace %s, which is not an answer to project %s, user %s; saved without it",
                   data.trace_id, data.project_id, data.user_id)
    return None


@feedback_router.post("/chat/feedback", status_code=status.HTTP_201_CREATED)
def chat_feedback(data: FeedbackRequest, request: Request, claims=Depends(auth.token_claims)):
    auth.check_scope(claims, project_id=data.project_id, user_id=data.user_id)
    limits.check_rate(limits.caller_key(request, claims, data.user_id))
    if data.conversation_id is None and data.trace_id is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Send the conversation_id or the trace_id that /chat returned.")
    trace_id = _own_trace_id(data)
    if trace_id is None and data.conversation_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="No answer given to this project and user has this trace_id.")
    try:
        feedback_id = default_feedback_store().add(
            data.rating, conversation_id=data.conversation_id, trace_id=trace_id, comment=data.comment,
            project_id=data.project_id, user_id=data.user_id)
    except sqlite3.Error as e:
        # Unlike a trace, a rating the user gave is not dropped silently.
        logger.error("Feedback not saved: %s", e)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The feedback could not be saved. Please try again.")
    return {"id": feedback_id, "status": "saved"}
