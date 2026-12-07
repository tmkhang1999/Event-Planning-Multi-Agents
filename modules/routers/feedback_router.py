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
from modules.services.trace_store import default_feedback_store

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


@feedback_router.post("/chat/feedback", status_code=status.HTTP_201_CREATED)
def chat_feedback(data: FeedbackRequest, request: Request, claims=Depends(auth.token_claims)):
    auth.check_scope(claims, project_id=data.project_id, user_id=data.user_id)
    limits.check_rate(limits.caller_key(request, claims, data.user_id))
    if data.conversation_id is None and data.trace_id is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Send the conversation_id or the trace_id that /chat returned.")
    try:
        feedback_id = default_feedback_store().add(
            data.rating, conversation_id=data.conversation_id, trace_id=data.trace_id, comment=data.comment,
            project_id=data.project_id, user_id=data.user_id)
    except sqlite3.Error as e:
        # Unlike a trace, a rating the user gave is not dropped silently.
        logger.error("Feedback not saved: %s", e)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The feedback could not be saved. Please try again.")
    return {"id": feedback_id, "status": "saved"}
