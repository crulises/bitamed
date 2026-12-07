"""Consent revocation and re-granting, including what the database trigger does."""

import os

import pytest
from sqlalchemy import text
from test_logbooks import FORM, _client, _member, _user

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)


async def _owner_with_logbook(app, maker):
    c, _ = await _client(app, await _user(maker))
    lid = (await c.post("/logbooks", data=FORM)).json()["id"]
    return c, lid


async def test_revoke_makes_the_logbook_read_only_but_readable(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    r = await owner.post(f"/logbooks/{lid}/consent/revoke", data={"note": "pidió baja"})
    d = (await owner.get(f"/logbooks/{lid}")).json()
    edit = await owner.patch(f"/logbooks/{lid}", data={"display_name": "X"})
    invite = await owner.post(f"/logbooks/{lid}/invitations", data={"email": "a@example.test"})
    assert r.status_code == 200 and r.json()["logbook_status"] == "consent_revoked"
    assert d["writable"] is False and d["consent"]["active"] is False
    assert edit.status_code == 403 and invite.status_code == 403
    async with maker() as s:
        detail = (
            await s.execute(
                text(
                    "SELECT detail::text FROM audit_log "
                    "WHERE logbook_id = :l AND action = 'consent.revoked'"
                ),
                {"l": lid},
            )
        ).scalar_one()
    assert "baja" not in detail


async def test_revoking_twice_conflicts(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    await owner.post(f"/logbooks/{lid}/consent/revoke")
    again = await owner.post(f"/logbooks/{lid}/consent/revoke")
    assert again.status_code == 409


async def test_granting_again_restores_writes_and_keeps_history(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    too_soon = await owner.post(f"/logbooks/{lid}/consent", data={"accept_consent": "true"})
    await owner.post(f"/logbooks/{lid}/consent/revoke")
    refused = await owner.post(f"/logbooks/{lid}/consent", data={"accept_consent": "false"})
    granted = await owner.post(f"/logbooks/{lid}/consent", data={"accept_consent": "true"})
    edit = await owner.patch(f"/logbooks/{lid}", data={"display_name": "X"})
    history = (await owner.get(f"/logbooks/{lid}/consent")).json()["history"]
    assert too_soon.status_code == 409 and refused.status_code == 400
    assert granted.status_code == 201 and granted.json()["logbook_status"] == "active"
    assert edit.status_code == 200
    assert len(history) == 2
    assert sum(h["revoked_at"] is None for h in history) == 1


async def test_only_the_owner_manages_consent(env):
    app, maker = env
    _, lid = await _owner_with_logbook(app, maker)
    editor = await _member(app, maker, lid, "editor")
    r1 = await editor.get(f"/logbooks/{lid}/consent")
    r2 = await editor.post(f"/logbooks/{lid}/consent/revoke")
    assert r1.status_code == 403 and r2.status_code == 403
