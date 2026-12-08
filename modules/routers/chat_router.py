import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from modules.routers.models import ChatRequest, ReportRequest
from modules.services import auth, limits, llm
from modules.services.chain.base_chain import StreamingConversationChain
from modules.services.graphs.event_database import choices
from modules.services.trace_store import default_store

logger = logging.getLogger(__name__)
chat_router = APIRouter()
base_chain = StreamingConversationChain()


def _last_trace_id() -> int:
    try:
        return default_store().last_id()
    except Exception:  # traces are optional; the lookup below then finds nothing
        return 0


def _turn_trace_id(conversation_id: str, after_id: int) -> int | None:
    """The id of the newest trace this turn wrote, for POST /chat/feedback. None when traces are off."""
    try:
        return default_store().latest_id("chat", conversation_id, after_id)
    except Exception as e:
        logger.error("Trace id of the chat turn not found, the answer has no trace_id: %s: %s", type(e).__name__, e)
        return None


def _failed(what: str, error: Exception) -> HTTPException:
    """The caller learns that it failed and what kind of error it was; the text of the error (it can name the
    database server or a table) goes to the log only."""
    logger.error("%s failed: %s: %s", what, type(error).__name__, error, exc_info=error)
    return HTTPException(status_code=500, detail=f"The {what} request failed ({type(error).__name__}). "
                                                 "The server log has the details.")


@chat_router.post("/chat")
def generate_chat_response(data: ChatRequest, request: Request, claims=Depends(auth.token_claims)):
    """Handles chat requests, generating responses based on the provided ChatRequest data.
    Plain def: a slow model call must not block other requests."""
    auth.check_scope(claims, project_id=data.project_id, user_id=data.user_id)
    limits.check_rate(limits.caller_key(request, claims, data.user_id))
    # Not the message: chat text is the user's and does not belong in the server log.
    logger.info("chat request: project %s, user %s, %s characters", data.project_id, data.user_id,
                len(data.message or ""))
    try:
        # Assign a unique conversation_id if it's not provided
        if data.conversation_id is None:
            data.conversation_id = base_chain.generate_id()

        # History and traces are kept under the conversation id inside this project and user, so the same id
        # sent for another project or user reads nothing of this conversation (auth.conversation_key).
        thread = auth.conversation_key(data.project_id, data.user_id, data.conversation_id)
        traces_before = _last_trace_id()
        asked = bool(data.message and data.message.strip()) or data.choice is not None
        try:
            turn = base_chain.generate_turn(
                thread, data.project_id, data.user_id, data.workspace_link, data.message or "",
                choice=data.choice.model_dump() if data.choice else None, accept_options=data.accept_options,
            ) if asked else {"message": "What can I help you with today?", "options": None}
        except choices.Expired as e:
            # Not an error of the server: the buttons on screen belong to an earlier turn.
            logger.info("chat choice refused: %s", e)
            raise HTTPException(status_code=409, detail="This choice is no longer open. Ask the question again.")

        content = {
            "conversation_id": data.conversation_id,
            "message": ' '.join(turn["message"].split()),
            # Send conversation_id and trace_id back with POST /chat/feedback to rate this answer.
            "trace_id": _turn_trace_id(thread, traces_before) if asked else None,
            # Things the user can pick instead of typing (README, "Options in chat answers"); null when none.
            "options": turn.get("options"),
            # The option this turn was answered for ({id, key}), clicked or typed; null for any other message.
            "picked": turn.get("picked"),
        }
        return JSONResponse(status_code=200, content=content)

    except Exception as e:
        if llm.model_error(e) or isinstance(e, HTTPException):
            raise  # the app's handler answers model failures with 503/504 and a plain message
        raise _failed("chat", e)


@chat_router.post("/report", dependencies=[Depends(limits.rate_limited)])
def generate_report_response(data: ReportRequest, claims=Depends(auth.token_claims)):
    """Handles report requests and provides a summary or report based on the ReportRequest data."""
    auth.check_scope(claims, project_id=data.project_id)
    if data.project_id is None:
        raise HTTPException(status_code=400, detail="project_id is required")
    try:
        content = {
            "data": base_chain.report(data.project_id)
        }
        return JSONResponse(status_code=200, content=content)
    except Exception as e:
        if llm.model_error(e) or isinstance(e, HTTPException):
            raise  # the app's handler answers model failures with 503/504 and a plain message
        raise _failed("report", e)
