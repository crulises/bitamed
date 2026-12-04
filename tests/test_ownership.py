"""Ownership transfer: exactly one owner, before and after."""

import asyncio
import os

import pytest
from sqlalchemy import text
from test_logbooks import FORM, _client, _user

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)


async def _join(maker, lid, role, joined="now()"):
    uid = await _user(maker)
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO membership (logbook_id, user_id, role, joined_at) "
                f"VALUES (:l, :u, :r, {joined})"
            ),
            {"l": lid, "u": uid, "r": role},
        )
        await s.commit()
    return uid


async def _setup(app, maker):
    owner_id = await _user(maker)
    c, _ = await _client(app, owner_id)
    lid = (await c.post("/logbooks", data=FORM)).json()["id"]
    return c, owner_id, lid


async def _roles(maker, lid) -> dict:
    async with maker() as s:
        rows = await s.execute(
            text("SELECT user_id, role::text FROM membership WHERE logbook_id = :l"),
            {"l": lid},
        )
        return {u: r for u, r in rows}


def _transfer(client, lid, to, name="Papá"):
    return client.post(
        f"/logbooks/{lid}/transfer-ownership",
        data={"new_owner_id": str(to), "confirm_name": name},
    )


async def test_transfer_swaps_roles_and_audits(env):
    app, maker = env
    owner, owner_id, lid = await _setup(app, maker)
    brother = await _join(maker, lid, "viewer")
    r = await _transfer(owner, lid, brother)
    assert r.status_code == 200
    assert await _roles(maker, lid) == {owner_id: "editor", brother: "owner"}
    # The old owner lost the owner-only powers; the new one has them.
    assert (await owner.get(f"/logbooks/{lid}/consent")).status_code == 403
    new, _ = await _client(app, brother)
    assert (await new.get(f"/logbooks/{lid}/consent")).status_code == 200
    async with maker() as s:
        n = (
            await s.execute(
                text(
                    "SELECT count(*) FROM audit_log WHERE logbook_id = :l "
                    "AND action = 'logbook.ownership_transferred'"
                ),
                {"l": lid},
            )
        ).scalar_one()
    assert n == 1


async def test_transfer_needs_confirmation_and_a_joined_member(env):
    app, maker = env
    owner, owner_id, lid = await _setup(app, maker)
    member = await _join(maker, lid, "editor")
    pending = await _join(maker, lid, "viewer", joined="NULL")
    stranger = await _user(maker)
    results = [
        await _transfer(owner, lid, member, name="otro"),
        await _transfer(owner, lid, owner_id),
        await _transfer(owner, lid, pending),
        await _transfer(owner, lid, stranger),
    ]
    assert [r.status_code for r in results] == [400, 400, 400, 400]
    assert (await _roles(maker, lid))[owner_id] == "owner"


async def test_only_the_owner_can_transfer(env):
    app, maker = env
    _, _, lid = await _setup(app, maker)
    editor = await _join(maker, lid, "editor")
    c, _ = await _client(app, editor)
    assert (await _transfer(c, lid, editor)).status_code == 403


async def test_no_transfer_while_consent_is_revoked(env):
    app, maker = env
    owner, _, lid = await _setup(app, maker)
    member = await _join(maker, lid, "editor")
    await owner.post(f"/logbooks/{lid}/consent/revoke")
    assert (await _transfer(owner, lid, member)).status_code == 403


async def test_concurrent_transfers_leave_exactly_one_owner(env):
    app, maker = env
    owner, _, lid = await _setup(app, maker)
    a = await _join(maker, lid, "editor")
    b = await _join(maker, lid, "editor")
    results = await asyncio.gather(_transfer(owner, lid, a), _transfer(owner, lid, b))
    assert sorted(r.status_code for r in results) == [200, 403]
    assert list((await _roles(maker, lid)).values()).count("owner") == 1


async def test_removal_racing_a_transfer_never_leaves_no_owner(env):
    app, maker = env
    owner, _, lid = await _setup(app, maker)
    heir = await _join(maker, lid, "editor")
    await asyncio.gather(
        _transfer(owner, lid, heir), owner.delete(f"/logbooks/{lid}/members/{heir}")
    )
    roles = list((await _roles(maker, lid)).values())
    assert roles.count("owner") == 1
