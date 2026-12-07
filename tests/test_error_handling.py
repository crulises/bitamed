"""Unhandled errors: generic body, a log line with the cause, full headers."""

import logging

from fastapi.testclient import TestClient

from app.main import app


def _boom() -> None:
    raise RuntimeError("secret internal detail")


app.add_api_route("/__test_boom", _boom)


def _client() -> TestClient:
    # Do not run the lifespan (no Redis in unit tests) and let the handler,
    # not the test client, deal with the exception.
    return TestClient(app, raise_server_exceptions=False)


def test_500_hides_the_cause_from_the_client():
    r = _client().get("/__test_boom")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text
    assert r.json()["request_id"] == r.headers["x-request-id"]


def test_500_still_carries_the_security_headers():
    r = _client().get("/__test_boom")
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"


def test_500_is_logged_with_cause_but_without_the_query_string(caplog):
    with caplog.at_level(logging.ERROR, logger="bitamed.errors"):
        _client().get("/__test_boom?patient=Jane+Doe")
    record = caplog.records[-1]
    assert record.exc_info is not None
    assert "/__test_boom" in record.getMessage()
    assert "Jane" not in record.getMessage()
