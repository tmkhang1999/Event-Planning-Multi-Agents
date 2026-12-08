"""Who may call the API: a signed token per request, checked against the ids in the request.

Off by default, because the system that will call this API (and whether it can sign tokens) is not decided.

  PLANZ_AUTH_MODE     off (default): no check, today's behaviour.
                      warn: every problem is logged and the request goes through; use it to see what would
                      be refused before turning enforce on.
                      enforce: 401 for a missing, expired or badly signed token, 403 when the token is for
                      another project, user or workspace.
                      Any other value is treated as enforce, so a typo cannot leave the API open.
  PLANZ_AUTH_SECRET   shared secret (32+ random characters). With enforce and no secret every protected
                      request gets 503: the API stays closed rather than open.
  PLANZ_CORS_ORIGINS  comma-separated origins a browser may call from, e.g.
                      "https://app.planz.vn,http://localhost:3000". Unset: any origin (today's behaviour).

The token is a standard JWT signed with HS256, so the caller can make it with any JWT library:
  header   {"alg": "HS256", "typ": "JWT"}
  payload  {"project_id": 7, "user_id": 3, "workspace_id": "default", "exp": <unix seconds>}
sent as "Authorization: Bearer <token>". project_id and user_id scope /chat, /report and /chat/feedback;
workspace_id scopes the template planner's events. A claim the token does not carry grants nothing.

A token for local testing (reads PLANZ_AUTH_SECRET from the environment or .env):
  python -m modules.services.auth --project-id 7 --user-id 3 --workspace-id default --ttl 3600
"""
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass, field, replace

from fastapi import HTTPException, Request, status

logger = logging.getLogger(__name__)

MODES = ("off", "warn", "enforce")
LEEWAY_S = 30  # clock difference allowed between the signer and this server
DEFAULT_TTL_S = 3600
MIN_SECRET_CHARS = 16
SCOPES = ("project_id", "user_id", "workspace_id")


class TokenError(ValueError):
    """The token cannot be trusted; the message says why and never contains the token or the secret."""


@dataclass(frozen=True)
class Claims:
    project_id: str | None
    user_id: str | None
    workspace_id: str | None
    exp: int
    where: str = field(default="request", compare=False)  # "POST /chat", for log lines only


def mode() -> str:
    raw = (os.getenv("PLANZ_AUTH_MODE") or "off").strip().lower()
    if raw in MODES:
        return raw
    logger.error("PLANZ_AUTH_MODE=%r is not one of %s; using enforce so the API is not left open", raw, MODES)
    return "enforce"


def _secret() -> bytes | None:
    raw = (os.getenv("PLANZ_AUTH_SECRET") or "").strip()
    return raw.encode("utf-8") if raw else None


def describe() -> dict:
    """For /healthcheck. Never the secret, only whether one is set."""
    secret = _secret()
    return {"mode": mode(), "secret_set": secret is not None,
            **({"warning": f"secret is shorter than {MIN_SECRET_CHARS} characters"}
               if secret is not None and len(secret) < MIN_SECRET_CHARS else {})}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(signing_input: str, secret: bytes) -> str:
    return _b64(hmac.new(secret, signing_input.encode("ascii"), hashlib.sha256).digest())


def mint_token(project_id=None, user_id=None, workspace_id=None, ttl_s: int = DEFAULT_TTL_S,
               secret: str | None = None, now: float | None = None) -> str:
    """A token for tests and local runs. The real caller signs its own with the same secret."""
    key = secret.encode("utf-8") if secret else _secret()
    if not key:
        raise TokenError("PLANZ_AUTH_SECRET is not set, so no token can be signed")
    payload = {"exp": int((now if now is not None else time.time()) + ttl_s)}
    for name, value in (("project_id", project_id), ("user_id", user_id), ("workspace_id", workspace_id)):
        if value is not None:
            payload[name] = value
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return f"{head}.{body}.{_sign(f'{head}.{body}', key)}"


def verify_token(token: str, secret: str | None = None, now: float | None = None) -> Claims:
    key = secret.encode("utf-8") if secret else _secret()
    if not key:
        raise TokenError("PLANZ_AUTH_SECRET is not set")
    parts = token.split(".")
    if len(parts) != 3:
        raise TokenError("token is not three dot-separated parts")
    head_b64, body_b64, signature = parts
    try:
        head = json.loads(_unb64(head_b64))
        # The signature is checked before the payload is read.
        if not isinstance(head, dict) or head.get("alg") != "HS256":
            raise TokenError("token is not signed with HS256")
        # Compared as bytes: compare_digest refuses text that is not ASCII, and the token is the caller's text.
        if not hmac.compare_digest(_sign(f"{head_b64}.{body_b64}", key).encode("ascii"), signature.encode("utf-8")):
            raise TokenError("signature does not match")
        payload = json.loads(_unb64(body_b64))
    except (ValueError, binascii.Error, UnicodeError) as e:
        if isinstance(e, TokenError):
            raise
        raise TokenError("token is not valid base64 JSON") from None
    if not isinstance(payload, dict):
        raise TokenError("payload is not a JSON object")
    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        raise TokenError("token has no expiry (exp)")
    if (now if now is not None else time.time()) > exp + LEEWAY_S:
        raise TokenError("token has expired")

    def text(name):
        value = payload.get(name)
        return None if value is None or isinstance(value, (dict, list, bool)) else str(value)
    return Claims(project_id=text("project_id"), user_id=text("user_id"), workspace_id=text("workspace_id"),
                  exp=int(exp))


def _where(request: Request) -> str:
    return f"{request.method} {request.url.path}"


def _refuse(code: int, reason: str, where: str = "request"):
    """warn: log and let the request through. enforce: answer with the reason."""
    if mode() == "warn":
        logger.warning("auth (warn mode, request allowed): %s: %s", where, reason)
        return None
    logger.info("auth refused %s: %s", where, reason)
    headers = {"WWW-Authenticate": "Bearer"} if code == status.HTTP_401_UNAUTHORIZED else None
    raise HTTPException(status_code=code, detail=reason, headers=headers)


async def token_claims(request: Request) -> Claims | None:
    """FastAPI dependency. None when auth is off, or in warn mode when the token is missing or bad.
    async so it runs on the event loop: it only reads a header and checks an HMAC."""
    current = mode()
    if current == "off":
        return None
    if _secret() is None:
        if current == "enforce":
            logger.error("PLANZ_AUTH_MODE=enforce but PLANZ_AUTH_SECRET is not set; refusing %s", request.url.path)
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                                detail="Sign-in is not configured on this server.")
        return _refuse(status.HTTP_401_UNAUTHORIZED, "PLANZ_AUTH_SECRET is not set, tokens cannot be checked",
                       _where(request))
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return _refuse(status.HTTP_401_UNAUTHORIZED, "Missing 'Authorization: Bearer <token>' header.",
                       _where(request))
    try:
        return replace(verify_token(token.strip()), where=_where(request))
    except TokenError as e:
        return _refuse(status.HTTP_401_UNAUTHORIZED, f"Invalid token: {e}.", _where(request))


def check_scope(claims: Claims | None, **expected) -> None:
    """The ids the request asks for must be the ids the token was signed for.
    check_scope(claims, project_id=data.project_id, user_id=data.user_id). No claims (auth off, or warn
    mode with a bad token that was already logged): nothing to compare."""
    if claims is None:
        return
    for name, wanted in expected.items():
        if name not in SCOPES:
            raise ValueError(f"unknown scope {name!r}; use one of {SCOPES}")
        granted = getattr(claims, name)
        if granted is None:
            _refuse(status.HTTP_403_FORBIDDEN, f"The token has no {name}, so it cannot be used here.", claims.where)
        elif wanted is None or str(wanted) != granted:
            _refuse(status.HTTP_403_FORBIDDEN, f"The token is not for this {name}.", claims.where)


def conversation_key(project_id, user_id, conversation_id) -> str:
    """The key a chat conversation is stored and traced under: the client's conversation id inside the
    project and the user of the request, e.g. "p7:u3:5f0c...".

    The conversation id comes from the client, so on its own it is a key anyone can send: with it alone, a
    request for project 8 could continue (and read back) a conversation held about project 7. With the
    project and the user in the key, the same id sent for another project or user is simply a new, empty
    conversation. The ids are the ones check_scope() compared with the token, so with PLANZ_AUTH_MODE=enforce
    nobody can pick them. The prefix is digits and fixed marks, so no conversation id can imitate another
    owner's key. Conversations stored before this key existed are not found again: they start over once."""
    def part(value) -> str:
        text = str(value).strip() if value is not None and not isinstance(value, bool) else ""
        return text if text.isascii() and text.isdigit() else "-"
    return f"p{part(project_id)}:u{part(user_id)}:{conversation_id}"


def owns_conversation_key(key, project_id, user_id) -> bool:
    """True when a stored conversation key (a chat trace's subject_id) was written for this project and user."""
    return isinstance(key, str) and key.startswith(conversation_key(project_id, user_id, ""))


def cors_origins() -> list:
    """Origins for the CORS middleware. Unset keeps today's behaviour: any origin."""
    raw = (os.getenv("PLANZ_CORS_ORIGINS") or "").strip()
    if not raw:
        return ["*"]
    origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    for origin in origins:
        if origin != "*" and not origin.startswith(("http://", "https://")):
            raise ValueError(f"PLANZ_CORS_ORIGINS has {origin!r}, which is not an origin; "
                             "example: https://app.planz.vn,http://localhost:3000")
    return origins or ["*"]


def _main(argv=None) -> int:
    import argparse
    try:  # the secret usually lives in .env
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description="Print a token signed with PLANZ_AUTH_SECRET, for local testing.")
    parser.add_argument("--project-id")
    parser.add_argument("--user-id")
    parser.add_argument("--workspace-id")
    parser.add_argument("--ttl", type=int, default=DEFAULT_TTL_S, help="seconds until the token expires")
    args = parser.parse_args(argv)
    try:
        print(mint_token(args.project_id, args.user_id, args.workspace_id, ttl_s=args.ttl))
    except TokenError as e:
        print(f"error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
