"""Test environment.

Settings are read at import time and refuse placeholder secrets, so the
variables are set before any `app` module is imported. Real values from a
developer's .env still win.
"""

import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-" + "x" * 32)
os.environ.setdefault("IP_HASH_SALT", "test-ip-salt-" + "y" * 32)
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://bitamed:bitamed@localhost/bitamed")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


# --- database-backed route tests ---------------------------------------------

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

import uuid  # noqa: E402

TEST_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(autouse=True)
def outbox(monkeypatch):
    """No test ever talks to a mail server; sent messages are collected here."""
    from app import mail
    from app.config import settings

    sent: list = []
    monkeypatch.setattr(settings, "smtp_host", "test.invalid")
    monkeypatch.setattr(mail, "_deliver", sent.append)
    return sent


@pytest_asyncio.fixture
async def env(monkeypatch):
    from app import audit, db
    from app.auth import sessions
    from app.main import app

    # The Redis client binds to the event loop it was created in, and every
    # test gets its own loop.
    monkeypatch.setattr(sessions, "_redis", None)

    engine = create_async_engine(TEST_URL, hide_parameters=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(audit, "async_session", maker)
    monkeypatch.setattr(db, "async_session", maker)

    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO legal_document "
                "(kind, lang, version, effective_from, body_md, content_hash) "
                "VALUES ('subject_consent', 'es', :v, now() - interval '1 day', 'texto', :h)"
            ),
            {"v": f"t-{uuid.uuid4().hex[:8]}", "h": uuid.uuid4().hex},
        )
        await s.commit()

    yield app, maker
    await sessions.get_redis().aclose()
    await engine.dispose()
