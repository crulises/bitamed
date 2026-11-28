"""Behaviour that lives in the database or crosses the request transaction.

Needs a disposable PostgreSQL with migrations applied, and never runs against
the development database: audit rows cannot be cleaned up afterwards, by
design. Opt in explicitly:

    TEST_DATABASE_URL=postgresql+asyncpg://bitamed:bitamed@localhost:55432/bitamed \\
        pytest tests/test_database.py
"""

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TEST_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture
def conn():
    engine = create_engine(TEST_URL.replace("+asyncpg", "+psycopg2"))
    with engine.connect() as c:
        yield c
    engine.dispose()


def _user(conn) -> uuid.UUID:
    return conn.execute(
        text(
            "INSERT INTO user_account (email, password_hash, display_name, status) "
            "VALUES (:e, 'x', 'Test User', 'active') RETURNING id"
        ),
        {"e": f"{uuid.uuid4().hex}@example.test"},
    ).scalar_one()


def _audit_row(conn, actor, logbook=None) -> int:
    return conn.execute(
        text(
            "INSERT INTO audit_log (action, actor_id, logbook_id) "
            "VALUES ('test.event', :a, :l) RETURNING id"
        ),
        {"a": actor, "l": logbook},
    ).scalar_one()


# --- audit_log is append-only ----------------------------------------------


def test_audit_log_rejects_update(conn):
    row = _audit_row(conn, _user(conn))
    with pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text("UPDATE audit_log SET action = 'x' WHERE id = :i"), {"i": row})


def test_audit_log_rejects_delete(conn):
    row = _audit_row(conn, _user(conn))
    with pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text("DELETE FROM audit_log WHERE id = :i"), {"i": row})


def test_audit_log_rejects_truncate(conn):
    with pytest.raises(DBAPIError, match="append-only"):
        conn.execute(text("TRUNCATE audit_log"))


def test_deleting_a_logbook_still_works_and_keeps_its_audit_rows(conn):
    """ON DELETE SET NULL is an UPDATE on audit_log; the trigger must let that
    one through or no logbook could ever be deleted."""
    owner = _user(conn)
    logbook = conn.execute(
        text(
            "INSERT INTO logbook (slug, display_name, patient_given_name, "
            "patient_family_name, created_by) "
            "VALUES (:s, 'L', 'Test', 'Patient', :u) RETURNING id"
        ),
        {"s": uuid.uuid4().hex, "u": owner},
    ).scalar_one()
    row = _audit_row(conn, owner, logbook)

    conn.execute(text("DELETE FROM logbook WHERE id = :i"), {"i": logbook})

    remaining = conn.execute(
        text("SELECT logbook_id FROM audit_log WHERE id = :i"), {"i": row}
    ).one()
    assert remaining.logbook_id is None
    conn.rollback()


# --- registration_request carries the hash only while pending ---------------


def test_reviewed_registration_cannot_keep_a_password_hash(conn):
    doc = conn.execute(
        text(
            "INSERT INTO legal_document (kind, lang, version, effective_from, "
            "body_md, content_hash) VALUES ('terms', 'es', :v, now(), 'x', 'h') "
            "RETURNING id"
        ),
        {"v": uuid.uuid4().hex},
    ).scalar_one()
    with pytest.raises(DBAPIError):
        conn.execute(
            text(
                "INSERT INTO registration_request (email, display_name, "
                "terms_document_id, password_hash, reviewed_at) "
                "VALUES ('a@example.test', 'A', :d, 'hash', now())"
            ),
            {"d": doc},
        )
    conn.rollback()


# --- transactions across a request -------------------------------------------


@pytest_asyncio.fixture
async def session_factory(monkeypatch):
    engine = create_async_engine(TEST_URL)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.db.async_session", factory)
    monkeypatch.setattr("app.audit.async_session", factory)
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_get_db_commits_when_the_handler_returns(session_factory):
    from app.audit import record
    from app.db import get_db

    marker = f"commit-{uuid.uuid4().hex}"
    gen = get_db()
    db = await gen.__anext__()
    await record(db, action=marker)
    with pytest.raises(StopAsyncIteration):
        await gen.__anext__()

    async with session_factory() as s:
        found = (
            await s.execute(text("SELECT 1 FROM audit_log WHERE action = :a"), {"a": marker})
        ).first()
    assert found is not None


@pytest.mark.asyncio
async def test_get_db_rolls_back_when_the_handler_raises(session_factory):
    from app.audit import record
    from app.db import get_db

    marker = f"rollback-{uuid.uuid4().hex}"
    gen = get_db()
    db = await gen.__anext__()
    await record(db, action=marker)
    with pytest.raises(RuntimeError):
        await gen.athrow(RuntimeError("handler failed"))

    async with session_factory() as s:
        found = (
            await s.execute(text("SELECT 1 FROM audit_log WHERE action = :a"), {"a": marker})
        ).first()
    assert found is None


@pytest.mark.asyncio
async def test_independent_audit_row_survives_a_failing_request(session_factory):
    from app.audit import record_independent
    from app.db import get_db

    marker = f"denied-{uuid.uuid4().hex}"
    gen = get_db()
    await gen.__anext__()
    await record_independent(action=marker)
    with pytest.raises(RuntimeError):
        await gen.athrow(RuntimeError("request failed after the audit row"))

    async with session_factory() as s:
        found = (
            await s.execute(text("SELECT 1 FROM audit_log WHERE action = :a"), {"a": marker})
        ).first()
    assert found is not None
