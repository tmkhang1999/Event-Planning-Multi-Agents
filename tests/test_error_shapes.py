"""Every error body has the same three fields, and the old `detail` is still there for old clients."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from modules.services import errors


class Ask(BaseModel):
    message: str
    user_id: int


@pytest.fixture
def api():
    app = FastAPI()
    errors.install(app)

    @app.post("/ask")
    def ask(body: Ask):
        return {"ok": True}

    @app.get("/busy")
    def busy():
        raise HTTPException(status_code=429, detail="Too many requests.", headers={"Retry-After": "7"})

    @app.get("/closed")
    def closed():
        raise HTTPException(status_code=409, detail="This choice is no longer open. Ask the question again.")

    @app.get("/odd")
    def odd():
        raise HTTPException(status_code=418, detail={"why": "teapot"})

    return TestClient(app, raise_server_exceptions=False)


def test_an_http_error_keeps_its_detail_and_headers_and_gains_a_code_and_message(api):
    answer = api.get("/busy")
    assert answer.status_code == 429 and answer.headers["Retry-After"] == "7"
    assert answer.json() == {"error": "rate_limited", "message": "Too many requests.", "detail": "Too many requests."}
    assert api.get("/closed").json()["error"] == "conflict"


def test_a_missing_field_names_it_in_the_message_and_keeps_the_list(api):
    answer = api.post("/ask", json={"message": "hi"})
    body = answer.json()
    assert answer.status_code == 422 and body["error"] == "invalid_request"
    assert "user_id" in body["message"] and body["message"].startswith("The request is not valid")
    assert isinstance(body["detail"], list) and body["detail"][0]["loc"][-1] == "user_id"
    assert "input" not in body["detail"][0]   # what the caller sent is not echoed back


def test_an_unknown_route_and_a_detail_that_is_not_text_still_get_the_shape(api):
    assert api.get("/nowhere").json() == {"error": "not_found", "message": "Not Found", "detail": "Not Found"}
    odd = api.get("/odd").json()
    assert odd["error"] == "client_error" and odd["detail"] == {"why": "teapot"} and isinstance(odd["message"], str)


def test_the_body_helper():
    assert errors.body(503, "Down.", code="model_unavailable") == {
        "error": "model_unavailable", "message": "Down.", "detail": "Down."}
    assert errors.code_for(599) == "server_error" and errors.code_for(504) == "request_timeout"


def test_the_app_uses_the_shape():
    import app as app_module
    client = TestClient(app_module.app, raise_server_exceptions=False)
    body = client.get("/no-such-route").json()
    assert set(body) == {"error", "message", "detail"} and body["error"] == "not_found"
