"""Signed tokens: off by default, logged in warn mode, 401/403 in enforce mode."""
import logging
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api_fakes
from conftest import import_skipping_init
from modules.services import auth

SECRET = "test-secret-0123456789abcdef-0123456789"
OLD_SECRET = "old-secret-0123456789abcdef-0123456789"
EVENT = {"template_id": "wedding_north", "date": "2027-04-18", "guests": 250, "budget": "300tr"}


def _bearer(**claims):
    return {"Authorization": "Bearer " + auth.mint_token(secret=SECRET, **claims)}


def _signed(payload: dict, secret: str = SECRET) -> str:
    """A token with exactly this payload, for the claims mint_token always fills in."""
    import json
    head = auth._b64(b'{"alg":"HS256","typ":"JWT"}')
    body = auth._b64(json.dumps(payload).encode())
    return f"{head}.{body}.{auth._sign(f'{head}.{body}', secret.encode())}"


def _payload(**changes) -> dict:
    base = {"aud": "planz-ai", "iat": 1000, "exp": 1600, "project_id": 7, "user_id": 3}
    base.update(changes)
    return {k: v for k, v in base.items() if v is not None}


@pytest.fixture(autouse=True)
def clean_auth_settings(monkeypatch):
    """A developer's own environment must not decide these tests, and counts start at zero."""
    for name in ("PLANZ_AUTH_SECRET_PREVIOUS", "PLANZ_AUTH_AUDIENCE", "PLANZ_AUTH_ISSUER", "PLANZ_AUTH_MAX_TTL_S",
                 "PLANZ_TRACE_ADMIN", "PLANZ_JOBS_API"):
        monkeypatch.delenv(name, raising=False)
    auth.reset_stats()


@pytest.fixture
def enforce(monkeypatch):
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", SECRET)


# ---------- the token itself ----------

def test_round_trip_keeps_the_ids_as_text():
    claims = auth.verify_token(auth.mint_token(7, 3, "ws-1", secret=SECRET), SECRET)
    assert (claims.project_id, claims.user_id, claims.workspace_id) == ("7", "3", "ws-1")


def test_any_jwt_library_can_sign_it():
    """Built by hand the way RFC 7519 says, not with mint_token."""
    import base64, hashlib, hmac, json, time
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    head = b64(json.dumps({"typ": "JWT", "alg": "HS256"}).encode())
    now = int(time.time())
    body = b64(json.dumps({"aud": "planz-ai", "iat": now, "exp": now + 60, "project_id": 7, "user_id": 3}).encode())
    sig = b64(hmac.new(SECRET.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    assert auth.verify_token(f"{head}.{body}.{sig}", SECRET).project_id == "7"


@pytest.mark.parametrize("token,why", [
    ("not-a-token", "three"),
    ("a.b", "three"),
    ("!!!.###.$$$", "base64"),
], ids=["no-dots", "two-parts", "not-base64"])
def test_malformed_tokens_say_why(token, why):
    with pytest.raises(auth.TokenError, match=why):
        auth.verify_token(token, SECRET)


def test_wrong_secret_expired_and_tampered_tokens_are_refused():
    good = auth.mint_token(7, 3, secret=SECRET)
    with pytest.raises(auth.TokenError, match="signature"):
        auth.verify_token(good, "another-secret-0123456789")
    with pytest.raises(auth.TokenError, match="expired"):
        auth.verify_token(auth.mint_token(7, 3, secret=SECRET, ttl_s=-3600), SECRET)
    head, body, sig = good.split(".")
    other_body = auth.mint_token(8, 3, secret="x" * 20).split(".")[1]  # project 8, signed by someone else
    with pytest.raises(auth.TokenError, match="signature"):
        auth.verify_token(f"{head}.{other_body}.{sig}", SECRET)
    with pytest.raises(auth.TokenError, match="signature"):
        auth.verify_token(f"{head}.{body}.ch\u1eef-k\u00fd", SECRET)  # non-ASCII must not crash the comparison


def test_unsigned_alg_none_token_is_refused():
    head = auth._b64(b'{"alg":"none","typ":"JWT"}')
    body = auth.mint_token(7, 3, secret=SECRET).split(".")[1]
    with pytest.raises(auth.TokenError, match="HS256"):
        auth.verify_token(f"{head}.{body}.", SECRET)


def test_a_token_without_expiry_is_refused():
    import json
    head = auth._b64(b'{"alg":"HS256","typ":"JWT"}')
    body = auth._b64(json.dumps({"project_id": 7}).encode())
    with pytest.raises(auth.TokenError, match="expiry"):
        auth.verify_token(f"{head}.{body}.{auth._sign(f'{head}.{body}', SECRET.encode())}", SECRET)


def test_clock_leeway_is_small(monkeypatch):
    token = auth.mint_token(7, 3, secret=SECRET, ttl_s=10, now=1000)
    assert auth.verify_token(token, SECRET, now=1010 + auth.LEEWAY_S).project_id == "7"
    with pytest.raises(auth.TokenError, match="expired"):
        auth.verify_token(token, SECRET, now=1011 + auth.LEEWAY_S)


# ---------- who the token is for, and how long it lives ----------

def test_a_token_made_for_another_service_is_refused(monkeypatch):
    """The same secret may sign tokens for other services of the backend; those must not open this one."""
    assert auth.verify_token(_signed(_payload()), SECRET, now=1000).project_id == "7"
    assert auth.verify_token(_signed(_payload(aud=["billing", "planz-ai"])), SECRET, now=1000).project_id == "7"
    for aud in (None, "billing", ["billing"], 7, {"planz-ai": True}):
        with pytest.raises(auth.TokenError, match="not made for this service"):
            auth.verify_token(_signed(_payload(aud=aud)), SECRET, now=1000)
    monkeypatch.setenv("PLANZ_AUTH_AUDIENCE", "planz-ai-staging")
    with pytest.raises(auth.TokenError, match="planz-ai-staging"):
        auth.verify_token(_signed(_payload()), SECRET, now=1000)
    assert auth.verify_token(auth.mint_token(7, secret=SECRET), SECRET).project_id == "7"  # mint follows the setting


def test_issuer_is_checked_only_when_one_is_configured(monkeypatch):
    assert auth.verify_token(_signed(_payload(iss="anyone")), SECRET, now=1000).project_id == "7"
    monkeypatch.setenv("PLANZ_AUTH_ISSUER", "planz-backend")
    assert auth.verify_token(_signed(_payload(iss="planz-backend")), SECRET, now=1000).project_id == "7"
    for iss in (None, "someone-else"):
        with pytest.raises(auth.TokenError, match="issuer"):
            auth.verify_token(_signed(_payload(iss=iss)), SECRET, now=1000)
    assert auth.verify_token(auth.mint_token(7, secret=SECRET), SECRET).project_id == "7"


def test_issue_time_is_required_and_cannot_be_in_the_future():
    with pytest.raises(auth.TokenError, match="iat"):
        auth.verify_token(_signed(_payload(iat=None)), SECRET, now=1000)
    with pytest.raises(auth.TokenError, match="iat"):
        auth.verify_token(_signed(_payload(iat="1000")), SECRET, now=1000)  # text is not a time
    with pytest.raises(auth.TokenError, match="future"):
        auth.verify_token(_signed(_payload(iat=1000 + auth.LEEWAY_S + 1)), SECRET, now=1000)
    assert auth.verify_token(_signed(_payload(iat=1000 + auth.LEEWAY_S)), SECRET, now=1000).project_id == "7"


def test_times_that_are_not_real_numbers_count_as_missing():
    """json.loads reads NaN and Infinity, and NaN compares False with everything: it must not pass a time check."""
    nan, inf = float("nan"), float("inf")
    for changes, why in (({"iat": nan}, "iat"), ({"exp": nan}, "expiry"), ({"exp": inf}, "expiry"),
                         ({"iat": True}, "iat"), ({"exp": "1600"}, "expiry")):
        with pytest.raises(auth.TokenError, match=why):
            auth.verify_token(_signed(_payload(**changes)), SECRET, now=1000)
    # a time that is not a number is ignored for nbf, which is optional
    assert auth.verify_token(_signed(_payload(nbf=nan)), SECRET, now=1000).project_id == "7"


def test_not_before_is_honoured():
    token = _signed(_payload(nbf=1200))
    with pytest.raises(auth.TokenError, match="not valid yet"):
        auth.verify_token(token, SECRET, now=1100)
    assert auth.verify_token(token, SECRET, now=1200).project_id == "7"


def test_a_token_that_lives_too_long_is_refused(monkeypatch, caplog):
    """A token valid for a year is a password: the backend must sign short ones and refresh them."""
    assert auth.verify_token(_signed(_payload(exp=1000 + 3600)), SECRET, now=1000).project_id == "7"
    with pytest.raises(auth.TokenError, match="longer than 3600 seconds"):
        auth.verify_token(_signed(_payload(exp=1000 + 3601)), SECRET, now=1000)
    with pytest.raises(auth.TokenError, match="longer"):
        auth.verify_token(auth.mint_token(7, secret=SECRET, ttl_s=86400), SECRET)
    monkeypatch.setenv("PLANZ_AUTH_MAX_TTL_S", "600")
    with pytest.raises(auth.TokenError, match="longer than 600 seconds"):
        auth.verify_token(_signed(_payload(exp=1000 + 601)), SECRET, now=1000)
    monkeypatch.setenv("PLANZ_AUTH_MAX_TTL_S", "a day")  # a typo falls back to the default and says so
    with caplog.at_level(logging.ERROR):
        assert auth.max_ttl_s() == auth.DEFAULT_MAX_TTL_S
    assert "a day" in caplog.text


def test_scope_is_read_as_words_and_the_token_id_is_kept():
    assert auth.verify_token(_signed(_payload(scope="admin reports", jti="t-1")), SECRET, now=1000).scopes \
        == ("admin", "reports")
    assert auth.verify_token(_signed(_payload(scope=["admin", 7])), SECRET, now=1000).scopes == ("admin",)
    plain = auth.verify_token(_signed(_payload(scope={"admin": True})), SECRET, now=1000)
    assert plain.scopes == () and plain.jti is None
    minted = auth.verify_token(auth.mint_token(7, secret=SECRET, scope="admin"), SECRET)
    assert minted.scopes == ("admin",) and len(minted.jti) == 32


# ---------- changing the secret without downtime ----------

def test_the_previous_secret_is_accepted_while_it_is_configured(monkeypatch):
    monkeypatch.setenv("PLANZ_AUTH_SECRET", SECRET)
    old = auth.mint_token(7, 3, secret=OLD_SECRET)
    with pytest.raises(auth.TokenError, match="signature"):
        auth.verify_token(old)
    monkeypatch.setenv("PLANZ_AUTH_SECRET_PREVIOUS", OLD_SECRET)
    assert auth.verify_token(old).project_id == "7"
    assert auth.verify_token(auth.mint_token(7, 3)).project_id == "7"
    # new tokens are signed with the current secret only
    assert auth.verify_token(auth.mint_token(7, 3), SECRET).project_id == "7"
    with pytest.raises(auth.TokenError, match="signature"):
        auth.verify_token(auth.mint_token(7, 3), OLD_SECRET)
    assert auth.describe()["previous_secret_set"] is True and OLD_SECRET not in str(auth.describe())


# ---------- modes ----------

def test_mode_defaults_to_off_and_a_typo_closes_the_api(monkeypatch, caplog):
    monkeypatch.delenv("PLANZ_AUTH_MODE", raising=False)
    assert auth.mode() == "off"
    monkeypatch.setenv("PLANZ_AUTH_MODE", " Warn ")
    assert auth.mode() == "warn"
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforced")
    with caplog.at_level(logging.ERROR):
        assert auth.mode() == "enforce"
    assert "enforced" in caplog.text


def test_describe_never_shows_the_secret(monkeypatch):
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", "short")
    out = auth.describe()
    assert out["mode"] == "enforce" and out["secret_set"] is True and "shorter" in out["warning"]
    assert "short" not in {k: v for k, v in out.items() if k != "warning"}.values()
    assert "'short'" not in str(out)


def test_describe_warns_when_operator_routes_are_on_and_auth_is_off(monkeypatch):
    monkeypatch.delenv("PLANZ_AUTH_MODE", raising=False)
    assert "warning" not in auth.describe()
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    monkeypatch.setenv("PLANZ_JOBS_API", "1")
    warning = auth.describe()["warning"]
    assert "/traces" in warning and "/reminders/run" in warning and "open to anyone" in warning
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", SECRET)
    assert "warning" not in auth.describe()


def test_check_scope_rejects_an_unknown_scope_name():
    claims = auth.verify_token(auth.mint_token(7, 3, secret=SECRET), SECRET)
    with pytest.raises(ValueError, match="unknown scope"):
        auth.check_scope(claims, projectid=7)


# ---------- plan and share routers ----------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for name in ("modules.routers.plan_router", "modules.routers.share_router"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router)
    app.include_router(import_skipping_init("modules.routers.share_router", "modules.routers").share_router)
    yield TestClient(app)
    for name in ("modules.routers.plan_router", "modules.routers.share_router"):
        sys.modules.pop(name, None)  # the stores inside point at this test's temp DB


def test_off_by_default_nothing_changes(client, monkeypatch):
    monkeypatch.delenv("PLANZ_AUTH_MODE", raising=False)
    created = client.post("/events", json=EVENT)
    assert created.status_code == 201
    event_id = created.json()["event"]["id"]
    assert client.get("/workspaces/default/events").json()["data"][0]["id"] == event_id
    assert client.post(f"/events/{event_id}/share-links", json={"label": "Nha gai"}).status_code == 201


def test_enforce_needs_a_token_for_every_plan_route(client, enforce):
    for method, path in (("get", "/templates"), ("get", "/workspaces/default/events"), ("get", "/events/x")):
        answer = getattr(client, method)(path)
        assert answer.status_code == 401, path
        assert answer.headers["www-authenticate"] == "Bearer" and "Authorization" in answer.json()["detail"]
    assert client.post("/events", json=EVENT).status_code == 401
    assert client.get("/templates", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert client.get("/templates", headers={"Authorization": "Basic abc"}).status_code == 401


def test_enforce_scopes_events_to_the_tokens_workspace(client, enforce):
    mine, theirs, none = _bearer(workspace_id="ws-a"), _bearer(workspace_id="ws-b"), _bearer(project_id=7, user_id=3)
    assert client.get("/templates", headers=none).status_code == 200  # a valid token is enough where no data is read
    assert client.post("/events", json={**EVENT, "workspace_id": "ws-a"}, headers=theirs).status_code == 403
    created = client.post("/events", json={**EVENT, "workspace_id": "ws-a"}, headers=mine)
    assert created.status_code == 201
    event_id = created.json()["event"]["id"]

    assert client.get("/workspaces/ws-a/events", headers=mine).json()["data"][0]["id"] == event_id
    listing = client.get("/workspaces/ws-a/events", headers=theirs)
    assert listing.status_code == 403 and "workspace_id" in listing.json()["detail"]
    no_scope = client.get("/workspaces/ws-a/events", headers=none)
    assert no_scope.status_code == 403 and "no workspace_id" in no_scope.json()["detail"]

    assert client.get(f"/events/{event_id}", headers=mine).status_code == 200
    for path, body in ((f"/events/{event_id}", None), (f"/events/{event_id}/digest", None),
                       (f"/events/{event_id}/reminders", None)):
        assert client.get(path, headers=theirs).status_code == 403, path
    for path, body in ((f"/events/{event_id}/ops", {"ops": []}), (f"/events/{event_id}/ask", {"question": "con gi?"}),
                       (f"/events/{event_id}/commands", {"text": "xong thiep"}),
                       (f"/events/{event_id}/shift-date", {"new_date": "2027-04-25"})):
        assert client.post(path, json=body, headers=theirs).status_code == 403, path


def test_enforce_scopes_proposals(client, enforce):
    mine, theirs = _bearer(workspace_id="ws-a"), _bearer(workspace_id="ws-b")
    event = client.post("/events", json={**EVENT, "workspace_id": "ws-a"}, headers=mine).json()["event"]
    result = client.post(f"/events/{event['id']}/commands", json={"text": "da coc nha hang 10tr", "today": "2026-12-02"},
                         headers=mine).json()
    proposal_id = result["options"][0]["proposal_id"]
    base = f"/events/{event['id']}/proposals/{proposal_id}"
    assert client.post(f"{base}/reject", headers=theirs).status_code == 403
    assert client.post(f"{base}/confirm", headers=theirs).status_code == 403
    assert client.post(f"{base}/confirm", headers=mine).status_code == 200


def test_enforce_share_links_owner_needs_a_token_guest_does_not(client, enforce):
    mine, theirs = _bearer(workspace_id="ws-a"), _bearer(workspace_id="ws-b")
    event_id = client.post("/events", json={**EVENT, "workspace_id": "ws-a"}, headers=mine).json()["event"]["id"]
    links = f"/events/{event_id}/share-links"
    assert client.post(links, json={"label": "Nha gai"}).status_code == 401
    assert client.post(links, json={"label": "Nha gai"}, headers=theirs).status_code == 403
    made = client.post(links, json={"label": "Nha gai"}, headers=mine)
    assert made.status_code == 201
    assert client.get(links, headers=theirs).status_code == 403
    assert client.delete(f"{links}/{made.json()['link']['id']}", headers=theirs).status_code == 403
    # The guest holds the link, not an account.
    assert client.get(made.json()["path"]).status_code == 200
    assert client.delete(f"{links}/{made.json()['link']['id']}", headers=mine).status_code == 200
    assert client.get(made.json()["path"]).status_code == 404


def test_warn_mode_logs_and_lets_the_request_through(client, monkeypatch, caplog):
    monkeypatch.setenv("PLANZ_AUTH_MODE", "warn")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", SECRET)
    with caplog.at_level(logging.WARNING, logger="modules.services.auth"):
        created = client.post("/events", json={**EVENT, "workspace_id": "ws-a"})
        assert created.status_code == 201
        assert "POST /events" in caplog.text and "Missing" in caplog.text
        caplog.clear()
        listing = client.get("/workspaces/ws-a/events", headers=_bearer(workspace_id="ws-b"))
        assert listing.status_code == 200 and len(listing.json()["data"]) == 1
        assert "GET /workspaces/ws-a/events" in caplog.text and "not for this workspace_id" in caplog.text
        caplog.clear()
        assert client.get("/workspaces/ws-a/events", headers=_bearer(workspace_id="ws-a")).status_code == 200
        assert caplog.text == ""


def test_enforce_without_a_secret_stays_closed(client, monkeypatch):
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.delenv("PLANZ_AUTH_SECRET", raising=False)
    answer = client.get("/templates", headers=_bearer(workspace_id="ws-a"))
    assert answer.status_code == 503 and "not configured" in answer.json()["detail"]


def test_a_short_secret_closes_enforce_and_is_only_reported_in_warn(client, monkeypatch, caplog):
    short = "only-20-characters!!"
    monkeypatch.setenv("PLANZ_AUTH_MODE", "enforce")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", short)
    token = {"Authorization": "Bearer " + auth.mint_token(workspace_id="ws-a", secret=short)}
    assert client.get("/templates", headers=token).status_code == 503
    assert auth.describe()["since_start"]["refused"] == {"no_secret": 1}
    monkeypatch.setenv("PLANZ_AUTH_MODE", "warn")
    with caplog.at_level(logging.WARNING, logger="modules.services.auth"):
        assert client.get("/templates", headers=token).status_code == 200
    assert "shorter than 32" in caplog.text and short not in caplog.text


def test_log_lines_never_hold_the_token(client, enforce, caplog):
    bad = auth.mint_token(workspace_id="ws-a", secret="another-secret-0123456789")
    good = auth.mint_token(workspace_id="ws-a", user_id=3, secret=SECRET)
    with caplog.at_level(logging.DEBUG):
        assert client.get("/templates", headers={"Authorization": f"Bearer {bad}"}).status_code == 401
        assert client.get("/templates", headers={"Authorization": f"Bearer {good}"}).status_code == 200
    assert bad not in caplog.text and good not in caplog.text and SECRET not in caplog.text
    # the line an operator reads after an incident: who was let in, to what, with which token id
    jti = auth.verify_token(good, SECRET).jti
    assert f"auth ok: GET /templates user=3 project=None workspace=ws-a scope=- jti={jti}" in caplog.text


def test_healthcheck_counts_show_what_enforce_would_refuse(client, monkeypatch):
    """The rollout: run warn, read the counts, switch to enforce when 'refused' stays empty."""
    monkeypatch.setenv("PLANZ_AUTH_MODE", "warn")
    monkeypatch.setenv("PLANZ_AUTH_SECRET", SECRET)
    assert client.get("/templates").status_code == 200
    assert client.get("/templates", headers={"Authorization": "Bearer junk"}).status_code == 200
    assert client.get("/workspaces/ws-a/events", headers=_bearer(workspace_id="ws-b")).status_code == 200
    # one request is counted once, though the router and the handler both ask for the token
    assert client.get("/workspaces/ws-a/events", headers=_bearer(workspace_id="ws-a")).status_code == 200
    assert auth.describe()["since_start"] == {
        "accepted": 2, "refused": {"missing_token": 1, "invalid_token": 1, "wrong_scope": 1}}


# ---------- operator routes: every project's data, so a user's token is not enough ----------

@pytest.fixture
def operator(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANZ_STATE_DB", str(tmp_path / "state.sqlite"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    names = ("modules.routers.plan_router", "modules.routers.trace_router")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = FastAPI()
    app.include_router(import_skipping_init("modules.routers.plan_router", "modules.routers").plan_router)
    app.include_router(import_skipping_init("modules.routers.trace_router", "modules.routers").trace_router)
    yield TestClient(app)
    for name in names:
        sys.modules.pop(name, None)


TRACE_ROUTES = (("get", "/traces"), ("get", "/traces/sample"), ("get", "/traces/failure-types"),
                ("get", "/traces/usage"), ("get", "/traces/feedback"), ("get", "/traces/1"))


def test_operator_routes_need_the_admin_scope(operator, enforce, monkeypatch):
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    monkeypatch.setenv("PLANZ_JOBS_API", "1")
    user = _bearer(project_id=7, user_id=3, workspace_id="default")
    admin = _bearer(scope="admin")
    for method, path in TRACE_ROUTES + (("post", "/reminders/run"),):
        assert getattr(operator, method)(path).status_code == 401, path
        refused = getattr(operator, method)(path, headers=user)
        assert refused.status_code == 403 and "admin" in refused.json()["detail"], path
        assert getattr(operator, method)(path, headers=admin).status_code in (200, 404), path  # 404: no trace 1
    assert operator.post("/traces/1/review", json={"failure_type": "ok"}, headers=user).status_code == 403
    assert operator.get("/traces", headers=admin).json() == {"data": []}
    assert operator.post("/reminders/run", headers=admin).json()["data"]["channel"] == "log"
    # an admin token is not a user: it names no workspace, so it reads no one's events
    assert operator.get("/workspaces/default/events", headers=admin).status_code == 403


def test_operator_routes_stay_hidden_when_their_switch_is_off(operator, enforce):
    admin = _bearer(scope="admin")
    for method, path in TRACE_ROUTES + (("post", "/reminders/run"),):
        assert getattr(operator, method)(path, headers=admin).status_code == 404, path
    assert operator.get("/traces").status_code == 404  # no hint that the route exists


def test_operator_routes_follow_only_their_switch_when_auth_is_off(operator, monkeypatch):
    monkeypatch.delenv("PLANZ_AUTH_MODE", raising=False)
    monkeypatch.setenv("PLANZ_TRACE_ADMIN", "1")
    assert operator.get("/traces").status_code == 200
    assert operator.post("/reminders/run").status_code == 404


# ---------- /chat, /report and the planner endpoints (chains replaced: no MySQL, no model) ----------

@pytest.fixture
def api(monkeypatch, tmp_path):
    yield api_fakes.client(monkeypatch, tmp_path)
    api_fakes.forget_routers()


CHAT = {"conversation_id": None, "project_id": "7", "user_id": 3, "workspace_link": None, "message": "hi"}


def test_chat_is_open_when_auth_is_off(api, monkeypatch):
    monkeypatch.delenv("PLANZ_AUTH_MODE", raising=False)
    answer = api.post("/chat", json=CHAT)
    assert answer.status_code == 200 and answer.json()["message"] == "answer for project 7 user 3"


def test_chat_and_report_need_a_token_for_that_project_and_user(api, enforce):
    assert api.post("/chat", json=CHAT).status_code == 401
    assert api.post("/chat", json=CHAT, headers=_bearer(project_id=7, user_id=3)).status_code == 200
    other_project = api.post("/chat", json=CHAT, headers=_bearer(project_id=8, user_id=3))
    assert other_project.status_code == 403 and "project_id" in other_project.json()["detail"]
    other_user = api.post("/chat", json=CHAT, headers=_bearer(project_id=7, user_id=4))
    assert other_user.status_code == 403 and "user_id" in other_user.json()["detail"]
    # A body that leaves the ids out cannot borrow the token's scope either.
    assert api.post("/chat", json={**CHAT, "project_id": None}, headers=_bearer(project_id=7, user_id=3)).status_code == 403
    # A token with only a workspace grants no project.
    assert api.post("/chat", json=CHAT, headers=_bearer(workspace_id="ws-a")).status_code == 403

    assert api.post("/report", json={"project_id": "7"}).status_code == 401
    assert api.post("/report", json={"project_id": "7"}, headers=_bearer(project_id=8)).status_code == 403
    assert api.post("/report", json={"project_id": "7"}, headers=_bearer(project_id=7)).status_code == 200


def test_planner_endpoints_need_any_valid_token(api, enforce):
    body = {"conversation_id": None, "message": "dam cuoi 300 khach"}
    assert api.post("/try", json=body).status_code == 401
    assert api.post("/description", json={"table_before_event_day": "[]", "table_on_the_event_day": "[]",
                                          "table_after_the_event_day": "[]"}).status_code == 401
    assert api.post("/try", json=body, headers=_bearer(user_id=3)).status_code == 200


def test_owner_key_files_planner_state_under_the_tokens_user():
    def claims(**ids):
        return auth.verify_token(auth.mint_token(secret=SECRET, **ids), SECRET)
    assert auth.owner_key(None, "abc") == "abc"  # auth off: as before
    assert auth.owner_key(claims(user_id=3, workspace_id="ws"), "abc") == "u3:abc"
    assert auth.owner_key(claims(workspace_id="ws a"), "abc") == "wws%20a:abc"
    assert auth.owner_key(claims(scope="admin"), "abc") == "abc"
    # no user id can be written to look like another user's key, and no conversation id can leave its owner
    assert auth.owner_key(claims(user_id="3:x"), "abc") != auth.owner_key(claims(user_id=3), "x:abc")
    assert auth.owner_key(claims(user_id=3), "u4:abc").startswith("u3:")


def test_planner_state_is_kept_per_token_user(api, enforce, monkeypatch):
    """Before: anyone holding a conversation id could read and edit that plan."""
    seen = []
    monkeypatch.setattr(api_fakes.FakeChain, "suggest_event_with_intake",
                        lambda self, message, conversation_id: seen.append(("try", conversation_id))
                        or {"response": "hello", "intake": None})
    monkeypatch.setattr(api_fakes.FakeChain, "generate_schedule",
                        lambda self, conversation_id, event: seen.append(("schedule", conversation_id)) or {"ok": 1},
                        raising=False)
    body = {"conversation_id": "shared-id", "message": "{}"}
    for path in ("/try", "/schedule"):
        for user in (3, 4):
            answer = api.post(path, json=body, headers=_bearer(user_id=user))
            assert answer.status_code == 200 and answer.json()["conversation_id"] == "shared-id"  # the id it sent
    assert seen == [("try", "u3:shared-id"), ("try", "u4:shared-id"),
                    ("schedule", "u3:shared-id"), ("schedule", "u4:shared-id")]


def test_planner_state_keeps_the_plain_id_when_auth_is_off(api, monkeypatch):
    monkeypatch.delenv("PLANZ_AUTH_MODE", raising=False)
    seen = []
    monkeypatch.setattr(api_fakes.FakeChain, "suggest_event_with_intake",
                        lambda self, message, conversation_id: seen.append(conversation_id)
                        or {"response": "hello", "intake": None})
    assert api.post("/try", json={"conversation_id": "c9", "message": "x"}).status_code == 200
    assert seen == ["c9"]


def test_a_missing_plan_is_reported_with_the_clients_own_id(api, enforce, monkeypatch):
    planner = sys.modules["modules.services.graphs.event_schedule.event_planner"]

    def no_plan(self, conversation_id, event):
        raise planner.PlanNotFoundError(f"No saved plan for conversation '{conversation_id}'.")
    monkeypatch.setattr(api_fakes.FakeChain, "generate_schedule", no_plan, raising=False)
    answer = api.post("/schedule", json={"conversation_id": "c1", "message": "{}"}, headers=_bearer(user_id=3))
    assert answer.status_code == 409 and "'c1'" in answer.json()["detail"] and "u3" not in answer.json()["detail"]


# ---------- CORS and the helper ----------

def test_cors_default_is_any_origin_and_a_list_narrows_it(monkeypatch):
    monkeypatch.delenv("PLANZ_CORS_ORIGINS", raising=False)
    assert auth.cors_origins() == ["*"]
    monkeypatch.setenv("PLANZ_CORS_ORIGINS", " https://app.planz.vn/ , http://localhost:3000 ,")
    assert auth.cors_origins() == ["https://app.planz.vn", "http://localhost:3000"]
    monkeypatch.setenv("PLANZ_CORS_ORIGINS", "app.planz.vn")
    with pytest.raises(ValueError, match="not an origin"):
        auth.cors_origins()


def test_cors_list_is_what_the_middleware_enforces(monkeypatch):
    from fastapi.middleware.cors import CORSMiddleware
    monkeypatch.setenv("PLANZ_CORS_ORIGINS", "https://app.planz.vn")
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=auth.cors_origins(), allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    app.get("/ping")(lambda: {"ok": True})
    c = TestClient(app)
    assert c.get("/ping", headers={"Origin": "https://app.planz.vn"}).headers["access-control-allow-origin"] \
        == "https://app.planz.vn"
    assert "access-control-allow-origin" not in c.get("/ping", headers={"Origin": "https://evil.example"}).headers


def test_command_line_helper_prints_a_token_that_verifies(monkeypatch, capsys):
    monkeypatch.setenv("PLANZ_AUTH_SECRET", SECRET)
    assert auth._main(["--project-id", "7", "--user-id", "3", "--ttl", "60"]) == 0
    token = capsys.readouterr().out.strip()
    assert auth.verify_token(token).user_id == "3"
    assert auth._main(["--scope", "admin", "--ttl", "60"]) == 0
    admin = capsys.readouterr().out.strip()
    assert auth.verify_token(admin).scopes == ("admin",)
    # --verify: the check a backend developer runs on the first token their code signs
    assert auth._main(["--verify", token]) == 0
    said = capsys.readouterr().out
    assert "valid: project_id=7 user_id=3" in said and token not in said
    assert auth._main(["--verify", auth.mint_token(7, secret=OLD_SECRET)]) == 1
    assert "signature" in capsys.readouterr().out
    monkeypatch.delenv("PLANZ_AUTH_SECRET")
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)  # a developer's .env must not leak in
    assert auth._main(["--project-id", "7"]) == 1
    assert "PLANZ_AUTH_SECRET" in capsys.readouterr().out


# ---------- a conversation belongs to one project and one user ----------

def test_conversation_key_holds_the_project_and_the_user():
    assert auth.conversation_key("7", 3, "abc") == "p7:u3:abc" == auth.conversation_key(7, "3", "abc")
    assert auth.conversation_key("7", 3, "abc") != auth.conversation_key("8", 3, "abc")
    assert auth.conversation_key("7", 3, "abc") != auth.conversation_key("7", 4, "abc")
    # no id a client sends can turn its own key into another owner's
    assert auth.conversation_key("7", 3, "3:abc") != auth.conversation_key("7", 33, "abc")
    assert auth.conversation_key("7", 3, "p8:u3:abc").startswith("p7:u3:")
    # ids that are not numbers (the chat refuses such a project anyway) never land in a real owner's key
    assert auth.conversation_key("7 OR 1", None, "abc") == "p-:u-:abc"
    assert auth.conversation_key(True, 3, "abc") == "p-:u3:abc"


def test_chat_history_is_kept_per_project_and_user(api, monkeypatch):
    """The same conversation id sent for another project or user reaches the chain as another conversation."""
    seen = []
    monkeypatch.setattr(api_fakes.FakeChain, "generate_response",
                        lambda self, conversation_id, *a: seen.append(conversation_id) or "ok")
    mine = {**CHAT, "conversation_id": "shared-id"}
    for body in (mine, {**mine, "project_id": "8"}, {**mine, "user_id": 4}, mine):
        answer = api.post("/chat", json=body)
        # the client still gets its own id back
        assert answer.status_code == 200 and answer.json()["conversation_id"] == "shared-id"
    assert seen == ["p7:u3:shared-id", "p8:u3:shared-id", "p7:u4:shared-id", "p7:u3:shared-id"]


def test_turns_stored_under_one_owner_are_not_read_by_another(tmp_path):
    from conftest import import_graph_module
    memory = import_graph_module("modules.services.graphs.event_database.memory").ConversationMemory(
        str(tmp_path / "m.sqlite"))
    memory.add_interaction(auth.conversation_key(7, 3, "c1"), "budget of the wedding?", "<p>120,000,000</p>",
                           state={"spec": {"subject": "budgets"}})
    assert memory.last_state(auth.conversation_key(7, 3, "c1"))["spec"] == {"subject": "budgets"}
    for other in (auth.conversation_key(8, 3, "c1"), auth.conversation_key(7, 4, "c1"), "c1"):
        assert memory.get_conversation_history(other) == [] and memory.last_state(other) == {}
        assert memory.get_formatted_history(other) == ""
