"""One shape for every error body the API sends.

    {"error": "<code>", "message": "<one sentence for a person>", "detail": <as before>}

`error` is a stable code a client can branch on, `message` is text it can show. `detail` keeps what FastAPI
sent before (a string, or the list of fields for a 422), so a client written against the old bodies keeps
working. Headers the error carries (Retry-After, WWW-Authenticate) are kept.
"""
import logging

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
         409: "conflict", 413: "too_large", 422: "invalid_request", 429: "rate_limited", 500: "internal_error",
         502: "bad_gateway", 503: "unavailable", 504: "request_timeout"}


def code_for(status_code: int) -> str:
    return CODES.get(status_code) or ("client_error" if status_code < 500 else "server_error")


def body(status_code: int, message: str, detail=None, code: str | None = None) -> dict:
    return {"error": code or code_for(status_code), "message": message,
            "detail": message if detail is None else detail}


def _field_message(errors: list) -> str:
    """'message: Field required' from FastAPI's list, for a person to read; the list stays in detail."""
    parts = []
    for e in errors[:3]:
        where = ".".join(str(x) for x in (e.get("loc") or []) if x not in ("body", "query", "path"))
        parts.append(f"{where}: {e.get('msg')}" if where else str(e.get("msg")))
    more = f" (and {len(errors) - 3} more)" if len(errors) > 3 else ""
    return ("The request is not valid: " + "; ".join(parts) + more) if parts else "The request is not valid."


async def http_error(request, exc: StarletteHTTPException) -> JSONResponse:
    detail = exc.detail
    message = detail if isinstance(detail, str) and detail else code_for(exc.status_code).replace("_", " ")
    return JSONResponse(status_code=exc.status_code, content=body(exc.status_code, message, detail),
                        headers=getattr(exc, "headers", None))


async def validation_error(request, exc: RequestValidationError) -> JSONResponse:
    try:
        errors = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
    except Exception as e:  # an error list that cannot be read must not turn a 422 into a 500
        logger.error("Could not read a validation error: %s: %s", type(e).__name__, e)
        errors = []
    return JSONResponse(status_code=422, content=body(422, _field_message(errors), errors))


def install(app) -> None:
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
