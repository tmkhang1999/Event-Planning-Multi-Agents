"""Who may call the API: a signed token per request, checked against the ids in the request.

How it fits together
  The PlanZ backend is the only place that knows who is signed in and what they may open. After its own
  permission check it signs a short-lived token for one user in one project (or workspace) and hands it to
  the browser, which sends it here as "Authorization: Bearer <token>". This service keeps no users and sees
  no password: it checks the signature, who the token was made for and how long it lives, then compares the
  ids in the request with the ids in the token. What is stored on the way (chat history, planner state,
  traces) is filed under the ids of the token, never under an id the client chose.

Off by default, because the system that will call this API (and sign the tokens) is not connected yet.

  PLANZ_AUTH_MODE             off (default): no check.
                              warn: every problem is logged and counted and the request goes through; run it
                              first and read "since_start" in /healthcheck to see what enforce would refuse.
                              enforce: 401 for a missing, expired or badly signed token, 403 when the token is
                              for another project, user or workspace, or lacks the scope a route needs.
                              Any other value is treated as enforce, so a typo cannot leave the API open.
  PLANZ_AUTH_SECRET           shared secret, 32+ random characters (openssl rand -base64 48). With enforce and
                              no secret, or a shorter one, every protected request gets 503: closed, not open.
  PLANZ_AUTH_SECRET_PREVIOUS  the secret used before the last rotation. Tokens signed with it are still
                              accepted, so the backend and this service need not switch in the same second.
                              Remove it once the longest token life has passed.
  PLANZ_AUTH_AUDIENCE         the "aud" a token must carry (default planz-ai): a token the backend signed for
                              another service with the same secret is not accepted here.
  PLANZ_AUTH_ISSUER           when set, the "iss" a token must carry.
  PLANZ_AUTH_MAX_TTL_S        longest life of a token, exp - iat, in seconds (default 3600). A token that
                              never expires in practice is as good as a password.
  PLANZ_CORS_ORIGINS          comma-separated origins a browser may call from, e.g.
                              "https://app.planz.vn,http://localhost:3000". Unset: any origin.

The token is a standard JWT signed with HS256, so the backend can make it with any JWT library:
  header   {"alg": "HS256", "typ": "JWT"}
  payload  {"aud": "planz-ai", "iat": <unix seconds>, "exp": <unix seconds>,
            "project_id": 7, "user_id": 3, "workspace_id": "default"}
  optional "iss", "nbf", "jti" (an id of the token, written to the log), "scope" ("admin" for /traces and
           /reminders/run; several scopes are separated by spaces).
project_id and user_id scope /chat, /report and /chat/feedback; workspace_id scopes the template planner's
events. A claim the token does not carry grants nothing.

A token for local testing, and a check of one the backend made (reads the secret from the environment or .env):
  python -m modules.services.auth --project-id 7 --user-id 3 --workspace-id default --ttl 600
  python -m modules.services.auth --scope admin --ttl 300
  python -m modules.services.auth --verify <token>
"""
import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import os
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field, replace

from fastapi import HTTPException, Request, status

logger = logging.getLogger(__name__)

MODES = ("off", "warn", "enforce")
LEEWAY_S = 30  # clock difference allowed between the signer and this server
DEFAULT_TTL_S = 3600
DEFAULT_MAX_TTL_S = 3600
DEFAULT_AUDIENCE = "planz-ai"
MIN_SECRET_CHARS = 32
SCOPES = ("project_id", "user_id", "workspace_id")
ADMIN_SCOPE = "admin"

# Counted since the process started, for /healthcheck: in warn mode "refused" is what enforce would refuse.
_stats_lock = threading.Lock()
_stats = {"accepted": 0, "refused": {}}


class TokenError(ValueError):
    """The token cannot be trusted; the message says why and never contains the token or the secret."""


@dataclass(frozen=True)
class Claims:
    project_id: str | None
    user_id: str | None
    workspace_id: str | None
    exp: int
    scopes: tuple = ()
    jti: str | None = None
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


def _previous_secret() -> bytes | None:
    raw = (os.getenv("PLANZ_AUTH_SECRET_PREVIOUS") or "").strip()
    return raw.encode("utf-8") if raw else None


def audience() -> str:
    return (os.getenv("PLANZ_AUTH_AUDIENCE") or "").strip() or DEFAULT_AUDIENCE


def issuer() -> str | None:
    return (os.getenv("PLANZ_AUTH_ISSUER") or "").strip() or None


def max_ttl_s() -> int:
    raw = (os.getenv("PLANZ_AUTH_MAX_TTL_S") or "").strip()
    if not raw:
        return DEFAULT_MAX_TTL_S
    if not raw.isdigit() or int(raw) == 0:
        logger.error("PLANZ_AUTH_MAX_TTL_S=%r is not a positive number of seconds; using %s", raw, DEFAULT_MAX_TTL_S)
        return DEFAULT_MAX_TTL_S
    return int(raw)


def _count(kind: str | None = None) -> None:
    with _stats_lock:
        if kind is None:
            _stats["accepted"] += 1
        else:
            _stats["refused"][kind] = _stats["refused"].get(kind, 0) + 1


def reset_stats() -> None:
    with _stats_lock:
        _stats["accepted"] = 0
        _stats["refused"] = {}


def describe() -> dict:
    """For /healthcheck, which is public: never a secret, only whether one is set, and what was counted."""
    secret, current = _secret(), mode()
    warnings = []
    if secret is not None and len(secret) < MIN_SECRET_CHARS:
        warnings.append(f"secret is shorter than {MIN_SECRET_CHARS} characters"
                        + ("; protected routes answer 503" if current == "enforce" else ""))
    if current == "off":
        for switch, route in (("PLANZ_TRACE_ADMIN", "/traces"), ("PLANZ_JOBS_API", "/reminders/run")):
            if os.getenv(switch) == "1":
                warnings.append(f"{switch}=1 while auth is off: {route} is open to anyone who can reach the API")
    with _stats_lock:
        counted = {"accepted": _stats["accepted"], "refused": dict(_stats["refused"])}
    out = {"mode": current, "secret_set": secret is not None, "previous_secret_set": _previous_secret() is not None,
           "audience": audience(), "issuer": issuer(), "max_token_seconds": max_ttl_s(), "since_start": counted}
    if warnings:
        out["warning"] = "; ".join(warnings)
    return out


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(signing_input: str, secret: bytes) -> str:
    return _b64(hmac.new(secret, signing_input.encode("ascii"), hashlib.sha256).digest())


def mint_token(project_id=None, user_id=None, workspace_id=None, ttl_s: int = DEFAULT_TTL_S,
               secret: str | None = None, now: float | None = None, scope: str | None = None) -> str:
    """A token for tests, local runs and operator jobs. The backend signs its own with the same secret.
    Always signed with the current secret, never with the previous one."""
    key = secret.encode("utf-8") if secret else _secret()
    if not key:
        raise TokenError("PLANZ_AUTH_SECRET is not set, so no token can be signed")
    issued = int(now if now is not None else time.time())
    payload = {"aud": audience(), "iat": issued, "exp": issued + int(ttl_s), "jti": uuid.uuid4().hex}
    if issuer():
        payload["iss"] = issuer()
    for name, value in (("project_id", project_id), ("user_id", user_id), ("workspace_id", workspace_id),
                        ("scope", scope)):
        if value is not None:
            payload[name] = value
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return f"{head}.{body}.{_sign(f'{head}.{body}', key)}"


def _number(payload: dict, name: str):
    """A time claim as a number, or None. NaN and Infinity are valid JSON for Python and compare False with
    everything, so a token with "iat": NaN would pass every time check; they count as missing."""
    value = payload.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def verify_token(token: str, secret: str | None = None, now: float | None = None) -> Claims:
    """The claims of a token that is signed by us, meant for this service and inside its life. Raises
    TokenError with the reason otherwise. secret: one key to check against (tests); default is the current
    secret and, when set, the previous one."""
    keys = [secret.encode("utf-8")] if secret else [k for k in (_secret(), _previous_secret()) if k]
    if not keys:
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
        given = signature.encode("utf-8")
        if not any(hmac.compare_digest(_sign(f"{head_b64}.{body_b64}", key).encode("ascii"), given) for key in keys):
            raise TokenError("signature does not match")
        payload = json.loads(_unb64(body_b64))
    except (ValueError, binascii.Error, UnicodeError) as e:
        if isinstance(e, TokenError):
            raise
        raise TokenError("token is not valid base64 JSON") from None
    if not isinstance(payload, dict):
        raise TokenError("payload is not a JSON object")
    clock = now if now is not None else time.time()
    exp, issued, not_before = _number(payload, "exp"), _number(payload, "iat"), _number(payload, "nbf")
    if exp is None:
        raise TokenError("token has no expiry (exp)")
    if clock > exp + LEEWAY_S:
        raise TokenError("token has expired")
    if issued is None:
        raise TokenError("token does not say when it was issued (iat)")
    if issued > clock + LEEWAY_S:
        raise TokenError("token was issued in the future (iat); check the clock of the signer")
    if not_before is not None and not_before > clock + LEEWAY_S:
        raise TokenError("token is not valid yet (nbf)")
    if exp - issued > max_ttl_s():
        raise TokenError(f"token lives longer than {max_ttl_s()} seconds (exp - iat)")
    meant_for = payload.get("aud")
    meant_for = [meant_for] if isinstance(meant_for, str) else meant_for if isinstance(meant_for, list) else []
    if audience() not in meant_for:
        raise TokenError(f"token is not made for this service (aud must be {audience()!r})")
    if issuer() and payload.get("iss") != issuer():
        raise TokenError("token comes from another issuer (iss)")

    def text(name):
        value = payload.get(name)
        return None if value is None or isinstance(value, (dict, list, bool)) else str(value)
    scope = payload.get("scope")
    scopes = tuple(scope.split()) if isinstance(scope, str) else \
        tuple(str(s) for s in scope if isinstance(s, str)) if isinstance(scope, list) else ()
    return Claims(project_id=text("project_id"), user_id=text("user_id"), workspace_id=text("workspace_id"),
                  exp=int(exp), scopes=scopes, jti=text("jti"))


def _where(request: Request) -> str:
    return f"{request.method} {request.url.path}"


def _refuse(code: int, reason: str, where: str = "request", kind: str = "other"):
    """warn: log, count and let the request through. enforce: answer with the reason."""
    _count(kind)
    if mode() == "warn":
        logger.warning("auth (warn mode, request allowed): %s: %s", where, reason)
        return None
    logger.info("auth refused %s: %s", where, reason)
    headers = {"WWW-Authenticate": "Bearer"} if code == status.HTTP_401_UNAUTHORIZED else None
    raise HTTPException(status_code=code, detail=reason, headers=headers)


async def token_claims(request: Request) -> Claims | None:
    """FastAPI dependency. None when auth is off, or in warn mode when the token is missing or bad.
    async so it runs on the event loop: it only reads a header and checks an HMAC.
    The outcome is kept on the request: a route that names this dependency twice (router and handler, or
    through admin_claims) is checked, counted and logged once."""
    if hasattr(request.state, "planz_claims"):
        return request.state.planz_claims
    request.state.planz_claims = claims = await _read_claims(request)
    return claims


async def _read_claims(request: Request) -> Claims | None:
    current = mode()
    if current == "off":
        return None
    secret = _secret()
    if secret is None or len(secret) < MIN_SECRET_CHARS:
        problem = "PLANZ_AUTH_SECRET is not set" if secret is None else \
            f"PLANZ_AUTH_SECRET is shorter than {MIN_SECRET_CHARS} characters"
        if current == "enforce":
            _count("no_secret")
            logger.error("PLANZ_AUTH_MODE=enforce but %s; refusing %s", problem, request.url.path)
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                                detail="Sign-in is not configured on this server.")
        if secret is None:
            return _refuse(status.HTTP_401_UNAUTHORIZED, f"{problem}, tokens cannot be checked", _where(request),
                           "no_secret")
        logger.warning("auth (warn mode): %s; enforce would answer 503", problem)
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return _refuse(status.HTTP_401_UNAUTHORIZED, "Missing 'Authorization: Bearer <token>' header.",
                       _where(request), "missing_token")
    try:
        claims = replace(verify_token(token.strip()), where=_where(request))
    except TokenError as e:
        return _refuse(status.HTTP_401_UNAUTHORIZED, f"Invalid token: {e}.", _where(request), "invalid_token")
    _count()
    # The audit line: who was let in, to what. Ids only, never the token.
    logger.info("auth ok: %s user=%s project=%s workspace=%s scope=%s jti=%s", claims.where, claims.user_id,
                claims.project_id, claims.workspace_id, " ".join(claims.scopes) or "-", claims.jti or "-")
    return claims


async def admin_claims(request: Request) -> Claims | None:
    """Dependency for operator routes (/traces, /reminders/run): the token must carry scope "admin".
    Those routes show every project's data, so a user's token for one project must not open them.
    With auth off they stay behind their own switches only, as before (see describe() for the warning)."""
    claims = await token_claims(request)
    if claims is not None and ADMIN_SCOPE not in claims.scopes:
        _refuse(status.HTTP_403_FORBIDDEN, "The token has no admin scope.", claims.where, "wrong_scope")
    return claims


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
            _refuse(status.HTTP_403_FORBIDDEN, f"The token has no {name}, so it cannot be used here.", claims.where,
                    "wrong_scope")
        elif wanted is None or str(wanted) != granted:
            _refuse(status.HTTP_403_FORBIDDEN, f"The token is not for this {name}.", claims.where, "wrong_scope")


def owner_key(claims: Claims | None, conversation_id: str) -> str:
    """The key planner state (/try, /schedule) is stored under. Those routes name no project, so with a token
    the conversation belongs to the token's user, or to its workspace when it names no user: the same
    conversation id sent with someone else's token is a new, empty conversation. Without a token (auth off,
    or a token with neither id) the id is used as sent, as before. The owner part is percent-encoded, so no
    id can be written to look like another owner's key."""
    if claims is None:
        return conversation_id
    for mark, value in (("u", claims.user_id), ("w", claims.workspace_id)):
        if value:
            return f"{mark}{urllib.parse.quote(str(value), safe='')}:{conversation_id}"
    return conversation_id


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
    parser = argparse.ArgumentParser(description="Print a token signed with PLANZ_AUTH_SECRET (local testing, "
                                                 "operator jobs), or check a token someone else signed.")
    parser.add_argument("--project-id")
    parser.add_argument("--user-id")
    parser.add_argument("--workspace-id")
    parser.add_argument("--scope", help='e.g. "admin" for /traces and /reminders/run')
    parser.add_argument("--ttl", type=int, default=DEFAULT_TTL_S, help="seconds until the token expires")
    parser.add_argument("--verify", metavar="TOKEN", help="check this token and print what it grants")
    args = parser.parse_args(argv)
    try:
        if args.verify:
            claims = verify_token(args.verify)
            print(f"valid: project_id={claims.project_id} user_id={claims.user_id} workspace_id={claims.workspace_id} "
                  f"scope={' '.join(claims.scopes) or '-'} expires_in={int(claims.exp - time.time())}s")
        else:
            print(mint_token(args.project_id, args.user_id, args.workspace_id, ttl_s=args.ttl, scope=args.scope))
    except TokenError as e:
        print(f"error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
