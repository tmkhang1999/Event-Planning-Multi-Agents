from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from modules.routers.models import ChatRequest, ReportRequest
from modules.services import auth, limits, llm
from modules.services.chain.base_chain import StreamingConversationChain

chat_router = APIRouter()
base_chain = StreamingConversationChain()


@chat_router.post("/chat")
def generate_chat_response(data: ChatRequest, request: Request, claims=Depends(auth.token_claims)):
    """Handles chat requests, generating responses based on the provided ChatRequest data.
    Plain def: a slow model call must not block other requests."""
    auth.check_scope(claims, project_id=data.project_id, user_id=data.user_id)
    limits.check_rate(limits.caller_key(request, claims, data.user_id))
    print(f"Input: {data}")
    try:
        # Assign a unique conversation_id if it's not provided
        if data.conversation_id is None:
            data.conversation_id = base_chain.generate_id()

        # Generate a response based on the provided message or use a default prompt
        response_message = base_chain.generate_response(
            data.conversation_id, data.project_id, data.user_id, data.workspace_link, data.message
        ) if data.message else "What can I help you with today?"

        content = {
            "conversation_id": data.conversation_id,
            "message": ' '.join(response_message.split())

        }
        return JSONResponse(status_code=200, content=content)

    except Exception as e:
        if llm.model_error(e) or isinstance(e, HTTPException):
            raise  # the app's handler answers model failures with 503/504 and a plain message
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else ''}")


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
        print(content)
        return JSONResponse(status_code=200, content=content)
    except Exception as e:
        if llm.model_error(e) or isinstance(e, HTTPException):
            raise  # the app's handler answers model failures with 503/504 and a plain message
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else ''}")
