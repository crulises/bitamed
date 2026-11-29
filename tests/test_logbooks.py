"""Logbook create, list and read, through the real app and a real database.

The request session and the independent audit session are both pointed at the
throwaway test database. Sessions live in the Redis from REDIS_URL under keys
that expire on their own.
"""

import os
import uuid

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TEST_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")

FORM = {
    "display_name": "Papá",
    "patient_given_name": "Roberto",
    "patient_family_name": "Ejemplo",
    "accept_consent": "true",
}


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


async def _user(maker) -> uuid.UUID:
    async with maker() as s:
        uid = (
            await s.execute(
                text(
                    "INSERT INTO user_account (email, password_hash, display_name, status) "
                    "VALUES (:e, 'x', 'Tester', 'active') RETURNING id"
                ),
                {"e": f"{uuid.uuid4().hex}@example.test"},
            )
        ).scalar_one()
        await s.commit()
    return uid


async def _client(app, uid) -> tuple[httpx.AsyncClient, str]:
    from app.auth.sessions import create_session

    raw, data = await create_session(uid)
    c = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        cookies={"bitamed_session": raw},
        headers={"x-csrf-token": data.csrf_token},
    )
    return c, data.csrf_token


async def test_create_records_logbook_owner_consent_and_audit(env):
    app, maker = env
    uid = await _user(maker)
    c, _ = await _client(app, uid)
    async with c:
        r = await c.post("/logbooks", data=FORM)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["role"] == "owner" and body["status"] == "active"

    async with maker() as s:
        lid = body["id"]
        role = (
            await s.execute(
                text("SELECT role FROM membership WHERE logbook_id = :l AND user_id = :u"),
                {"l": lid, "u": uid},
            )
        ).scalar_one()
        consents = (
            await s.execute(
                text("SELECT count(*) FROM subject_consent WHERE logbook_id = :l AND revoked_at IS NULL"),
                {"l": lid},
            )
        ).scalar_one()
        actions = (
            await s.execute(
                text("SELECT action FROM audit_log WHERE logbook_id = :l ORDER BY id"),
                {"l": lid},
            )
        ).scalars().all()
    assert role == "owner"
    assert consents == 1
    assert actions == ["logbook.created", "consent.granted"]


async def test_create_without_consent_creates_nothing(env):
    app, maker = env
    uid = await _user(maker)
    c, _ = await _client(app, uid)
    async with c:
        r = await c.post("/logbooks", data={**FORM, "accept_consent": "false"})
    assert r.status_code == 400
    async with maker() as s:
        n = (
            await s.execute(
                text("SELECT count(*) FROM logbook WHERE created_by = :u"), {"u": uid}
            )
        ).scalar_one()
    assert n == 0


async def test_legal_representative_needs_a_basis(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        r = await c.post("/logbooks", data={**FORM, "capacity": "legal_representative"})
    assert r.status_code == 400


async def test_create_requires_csrf_token(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        r = await c.post("/logbooks", data=FORM, headers={"x-csrf-token": "wrong"})
    assert r.status_code == 403


async def test_create_requires_login(env):
    app, _ = env
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        r = await c.post("/logbooks", data=FORM)
    assert r.status_code == 401


async def test_list_shows_only_own_logbooks(env):
    app, maker = env
    a, b = await _user(maker), await _user(maker)
    ca, _ = await _client(app, a)
    cb, _ = await _client(app, b)
    async with ca, cb:
        mine = (await ca.post("/logbooks", data=FORM)).json()
        await cb.post("/logbooks", data={**FORM, "display_name": "Otra"})
        listed = (await ca.get("/logbooks")).json()["logbooks"]
    assert [x["id"] for x in listed] == [mine["id"]]


async def test_stranger_gets_404_not_403(env):
    app, maker = env
    ca, _ = await _client(app, await _user(maker))
    cb, _ = await _client(app, await _user(maker))
    async with ca, cb:
        lid = (await ca.post("/logbooks", data=FORM)).json()["id"]
        r = await cb.get(f"/logbooks/{lid}")
    assert r.status_code == 404


async def test_owner_reads_detail_with_permissions(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        lid = (await c.post("/logbooks", data=FORM)).json()["id"]
        r = await c.get(f"/logbooks/{lid}")
    assert r.status_code == 200
    d = r.json()
    assert d["patient"]["given_name"] == "Roberto"
    assert d["consent"]["active"] is True and d["writable"] is True
    assert "member.invite" in d["permissions"]
    assert d["assignable_roles"] == ["viewer", "commenter", "editor"]
    assert "patient_national_id" not in str(d)


async def _member(app, maker, lid, role):
    uid = await _user(maker)
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO membership (logbook_id, user_id, role, joined_at) "
                "VALUES (:l, :u, :r, now())"
            ),
            {"l": lid, "u": uid, "r": role},
        )
        await s.commit()
    return (await _client(app, uid))[0]


async def test_owner_updates_only_sent_fields_and_audits_names_only(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        lid = (await c.post("/logbooks", data=FORM)).json()["id"]
        r = await c.patch(
            f"/logbooks/{lid}", data={"display_name": "Papi", "blood_type": "o+"}
        )
        d = (await c.get(f"/logbooks/{lid}")).json()
    assert r.status_code == 200 and sorted(r.json()["changed"]) == ["blood_type", "display_name"]
    assert d["display_name"] == "Papi" and d["patient"]["blood_type"] == "O+"
    assert d["patient"]["given_name"] == "Roberto"
    async with maker() as s:
        detail = (
            await s.execute(
                text(
                    "SELECT detail::text FROM audit_log "
                    "WHERE logbook_id = :l AND action = 'logbook.settings_changed'"
                ),
                {"l": lid},
            )
        ).scalar_one()
    assert "Papi" not in detail and "O+" not in detail


async def test_update_rejects_bad_values(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        lid = (await c.post("/logbooks", data=FORM)).json()["id"]
        r1 = await c.patch(f"/logbooks/{lid}", data={"blood_type": "Z"})
        r2 = await c.patch(f"/logbooks/{lid}", data={"default_locale": "xx"})
    assert r1.status_code == 400 and r2.status_code == 400


async def test_editor_cannot_update_or_delete(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        lid = (await c.post("/logbooks", data=FORM)).json()["id"]
    e = await _member(app, maker, lid, "editor")
    async with e:
        r1 = await e.patch(f"/logbooks/{lid}", data={"display_name": "X"})
        r2 = await e.request("DELETE", f"/logbooks/{lid}", data={"confirm_name": "Papá"})
    assert r1.status_code == 403 and r2.status_code == 403
    async with maker() as s:
        denied = (
            await s.execute(
                text(
                    "SELECT count(*) FROM audit_log "
                    "WHERE logbook_id = :l AND action = 'auth.permission_denied'"
                ),
                {"l": lid},
            )
        ).scalar_one()
    assert denied == 2


async def test_delete_needs_matching_name_then_removes_everything(env):
    app, maker = env
    uid = await _user(maker)
    c, _ = await _client(app, uid)
    async with c:
        lid = (await c.post("/logbooks", data=FORM)).json()["id"]
        bad = await c.request("DELETE", f"/logbooks/{lid}", data={"confirm_name": "otro"})
        ok = await c.request("DELETE", f"/logbooks/{lid}", data={"confirm_name": "Papá"})
        after = await c.get(f"/logbooks/{lid}")
    assert bad.status_code == 400 and ok.status_code == 200
    assert after.status_code == 404
    async with maker() as s:
        left = (
            await s.execute(
                text(
                    "SELECT (SELECT count(*) FROM logbook WHERE id = :l) + "
                    "(SELECT count(*) FROM membership WHERE logbook_id = :l) + "
                    "(SELECT count(*) FROM subject_consent WHERE logbook_id = :l)"
                ),
                {"l": lid},
            )
        ).scalar_one()
        audit = (
            await s.execute(
                text(
                    "SELECT detail::text, logbook_id FROM audit_log "
                    "WHERE entity_id = :l AND action = 'logbook.deleted'"
                ),
                {"l": lid},
            )
        ).one()
    assert left == 0
    assert audit[1] is None and "Papá" not in audit[0]
