"""POST /auth/token: the backend trades its API key for a short token for one user, to give to a browser.

Only needed when a browser calls this service directly. A backend that calls from its own server sends its
key on every request and never needs a token (modules/services/auth.py, "How it fits together").

The token is all the browser holds: it names one user in one project (or workspace), lasts minutes, and cannot
be widened by the browser. The backend asks for it after its own check that this user may open this project.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, model_validator

from modules.services import auth, limits

logger = logging.getLogger(__name__)
auth_router = APIRouter()


class TokenRequest(BaseModel):
    project_id: int | str | None = Field(None, description="The project the user may chat about.")
    user_id: int | str | None = Field(None, description="The user the token is for.")
    workspace_id: str | None = Field(None, max_length=limits.MAX_ID_CHARS,
                                     description="The workspace whose planner events the user may open.")
    ttl_s: int = Field(auth.DEFAULT_USER_TOKEN_TTL_S, ge=60, description="Seconds the token is valid for.")

    @model_validator(mode="after")
    def _names_someone(self):
        for value in (self.project_id, self.user_id):
            if isinstance(value, str) and (not value.strip() or len(value) > limits.MAX_ID_CHARS):
                raise ValueError(f"an id must be 1 to {limits.MAX_ID_CHARS} characters")
        if self.project_id is None and self.user_id is None and self.workspace_id is None:
            raise ValueError("give at least one of project_id, user_id, workspace_id: a token for no one opens nothing")
        return self


@auth_router.post("/auth/token")
def issue_token(data: TokenRequest, claims=Depends(auth.token_claims)):
    """Not waved through in warn mode: a token is a credential, so only a caller whose key was checked gets one.
    A user's own token cannot be traded for another, and this route never gives the admin scope."""
    if auth.mode() == "off":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="PLANZ_AUTH_MODE is off: no token is needed and none is issued.")
    if claims is None or not claims.service:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Only a server with a valid X-API-Key may ask for a user token.")
    longest = auth.max_ttl_s()
    if data.ttl_s > longest:
        raise HTTPException(status_code=422,  # the name of this constant differs between Starlette versions
                            detail=f"ttl_s may be at most {longest} seconds (PLANZ_AUTH_MAX_TTL_S).")
    try:
        token = auth.mint_token(data.project_id, data.user_id, data.workspace_id, ttl_s=data.ttl_s)
    except auth.TokenError as e:
        logger.error("Token asked by service %s not issued: %s", claims.service, e)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="User tokens are not configured on this server (PLANZ_AUTH_SECRET).")
    logger.info("token issued: by service=%s for user=%s project=%s workspace=%s ttl=%ss", claims.service,
                data.user_id, data.project_id, data.workspace_id, data.ttl_s)
    return {"token": token, "token_type": "Bearer", "expires_in": data.ttl_s}
