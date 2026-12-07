"""Every state-changing authenticated route must demand the CSRF token."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.auth import dependencies, routes
from app.auth.dependencies import get_current_user
from app.auth.sessions import SessionData
from app.db import get_db
from app.main import app

TOKEN = "csrf-token-for-tests"


class _FakeDb:
    def add(self, _obj) -> None:
        pass


@pytest.fixture
def client(monkeypatch):
    session = SessionData(
        user_id="00000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
        created_at=datetime.now(UTC),
        csrf_token=TOKEN,
    )

    async def fake_load_session(_raw: str):
        return session

    async def fake_destroy(_raw: str) -> None:
        return None

    class _User:
        id = "00000000-0000-0000-0000-000000000001"

    monkeypatch.setattr(dependencies, "load_session", fake_load_session)
    monkeypatch.setattr(routes, "destroy_session", fake_destroy)
    app.dependency_overrides[get_current_user] = lambda: _User()
    app.dependency_overrides[get_db] = lambda: _FakeDb()
    c = TestClient(app, raise_server_exceptions=False)
    c.cookies.set("bitamed_session", "anything")
    yield c
    app.dependency_overrides.clear()


def test_logout_without_token_is_rejected(client):
    assert client.post("/logout").status_code == 403


def test_logout_with_wrong_token_is_rejected(client):
    r = client.post("/logout", headers={"x-csrf-token": "nope"})
    assert r.status_code == 403


def test_logout_with_token_succeeds(client):
    r = client.post("/logout", headers={"x-csrf-token": TOKEN})
    assert r.status_code == 200
