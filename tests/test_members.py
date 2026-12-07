"""Invitations and membership management, through the real app."""

import uuid

import pytest
from sqlalchemy import text
from test_logbooks import FORM, _client, _member, _user

import os

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)


async def _user_with_email(maker, email) -> uuid.UUID:
    async with maker() as s:
        uid = (
            await s.execute(
                text(
                    "INSERT INTO user_account (email, password_hash, display_name, status) "
                    "VALUES (:e, 'x', 'Invitado', 'active') RETURNING id"
                ),
                {"e": email},
            )
        ).scalar_one()
        await s.commit()
    return uid


async def _owner_with_logbook(app, maker):
    c, _ = await _client(app, await _user(maker))
    lid = (await c.post("/logbooks", data=FORM)).json()["id"]
    return c, lid


def _email() -> str:
    return f"{uuid.uuid4().hex[:10]}@example.test"


async def test_invite_then_accept_makes_a_member(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    email = _email()
    invitee = await _user_with_email(maker, email)
    async with owner:
        inv = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": email, "role": "editor"})).json()
    c, _ = await _client(app, invitee)
    async with c:
        r = await c.post("/invitations/accept", data={"token": inv["token"]})
        d = await c.get(f"/logbooks/{lid}")
    assert r.status_code == 200 and r.json()["role"] == "editor"
    assert d.status_code == 200 and d.json()["role"] == "editor"


async def test_invitation_waits_for_an_account_that_does_not_exist_yet(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    email = _email()
    async with owner:
        inv = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": email})).json()
    invitee = await _user_with_email(maker, email)  # registers afterwards
    c, _ = await _client(app, invitee)
    async with c:
        r = await c.post("/invitations/accept", data={"token": inv["token"]})
    assert r.status_code == 200 and r.json()["role"] == "viewer"


async def test_token_alone_is_not_enough(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    async with owner:
        inv = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": _email()})).json()
    other, _ = await _client(app, await _user(maker))
    async with other:
        r = await other.post("/invitations/accept", data={"token": inv["token"]})
        n = await other.get(f"/logbooks/{lid}")
    assert r.status_code == 404 and n.status_code == 404


async def test_unknown_token_gives_the_same_answer(env):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    async with c:
        r = await c.post("/invitations/accept", data={"token": "nope"})
    assert r.status_code == 404


async def test_invitation_is_single_use(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    email = _email()
    invitee = await _user_with_email(maker, email)
    async with owner:
        inv = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": email})).json()
    c, _ = await _client(app, invitee)
    async with c:
        first = await c.post("/invitations/accept", data={"token": inv["token"]})
        second = await c.post("/invitations/accept", data={"token": inv["token"]})
    assert first.status_code == 200 and second.status_code == 404


async def test_expired_invitation_is_refused(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    email = _email()
    invitee = await _user_with_email(maker, email)
    async with owner:
        inv = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": email})).json()
    async with maker() as s:
        await s.execute(
            text("UPDATE invitation SET expires_at = now() - interval '1 minute' WHERE id = :i"),
            {"i": inv["id"]},
        )
        await s.commit()
    c, _ = await _client(app, invitee)
    async with c:
        r = await c.post("/invitations/accept", data={"token": inv["token"]})
    assert r.status_code == 404


async def test_revoked_and_replaced_invitations_stop_working(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    email = _email()
    invitee = await _user_with_email(maker, email)
    async with owner:
        old = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": email})).json()
        new = (await owner.post(f"/logbooks/{lid}/invitations", data={"email": email, "role": "commenter"})).json()
        pending = (await owner.get(f"/logbooks/{lid}/invitations")).json()["invitations"]
        revoked = await owner.delete(f"/logbooks/{lid}/invitations/{new['id']}")
    assert [i["id"] for i in pending] == [new["id"]]
    assert revoked.status_code == 200
    c, _ = await _client(app, invitee)
    async with c:
        r1 = await c.post("/invitations/accept", data={"token": old["token"]})
        r2 = await c.post("/invitations/accept", data={"token": new["token"]})
    assert r1.status_code == 404 and r2.status_code == 404


async def test_invite_validation_and_permissions(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    member_email = _email()
    member = await _user_with_email(maker, member_email)
    async with maker() as s:
        await s.execute(
            text("INSERT INTO membership (logbook_id, user_id, role, joined_at) VALUES (:l, :u, 'viewer', now())"),
            {"l": lid, "u": member},
        )
        await s.commit()
    async with owner:
        as_owner = await owner.post(f"/logbooks/{lid}/invitations", data={"email": _email(), "role": "owner"})
        existing = await owner.post(f"/logbooks/{lid}/invitations", data={"email": member_email})
        bad = await owner.post(f"/logbooks/{lid}/invitations", data={"email": "no-at-sign"})
    assert as_owner.status_code == 400
    assert existing.status_code == 409
    assert bad.status_code == 400
    editor = await _member(app, maker, lid, "editor")
    async with editor:
        r = await editor.post(f"/logbooks/{lid}/invitations", data={"email": _email()})
    assert r.status_code == 403


async def test_change_role_remove_and_owner_protection(env):
    app, maker = env
    owner_id = await _user(maker)
    owner, _ = await _client(app, owner_id)
    async with owner:
        lid = (await owner.post("/logbooks", data=FORM)).json()["id"]
    target = await _user(maker)
    async with maker() as s:
        await s.execute(
            text("INSERT INTO membership (logbook_id, user_id, role, joined_at) VALUES (:l, :u, 'viewer', now())"),
            {"l": lid, "u": target},
        )
        await s.commit()
    tclient, _ = await _client(app, target)
    async with owner:
        up = await owner.patch(f"/logbooks/{lid}/members/{target}", data={"role": "editor"})
        to_owner = await owner.patch(f"/logbooks/{lid}/members/{target}", data={"role": "owner"})
        on_owner = await owner.patch(f"/logbooks/{lid}/members/{owner_id}", data={"role": "viewer"})
        rm_owner = await owner.delete(f"/logbooks/{lid}/members/{owner_id}")
        members = (await owner.get(f"/logbooks/{lid}/members")).json()["members"]
        gone = await owner.delete(f"/logbooks/{lid}/members/{target}")
    assert up.status_code == 200
    assert to_owner.status_code == 400 and on_owner.status_code == 400 and rm_owner.status_code == 400
    assert {m["role"] for m in members} == {"owner", "editor"}
    assert gone.status_code == 200
    async with tclient:
        after = await tclient.get(f"/logbooks/{lid}")
    assert after.status_code == 404


async def test_member_list_hides_emails_from_non_managers_and_audit_has_no_email(env):
    app, maker = env
    owner, lid = await _owner_with_logbook(app, maker)
    email = _email()
    async with owner:
        await owner.post(f"/logbooks/{lid}/invitations", data={"email": email})
        owner_view = (await owner.get(f"/logbooks/{lid}/members")).json()["members"]
    viewer = await _member(app, maker, lid, "viewer")
    async with viewer:
        viewer_view = (await viewer.get(f"/logbooks/{lid}/members")).json()["members"]
    assert all("email" in m for m in owner_view)
    assert all("email" not in m for m in viewer_view)
    async with maker() as s:
        detail = (
            await s.execute(
                text("SELECT detail::text FROM audit_log WHERE logbook_id = :l AND action = 'member.invited'"),
                {"l": lid},
            )
        ).scalar_one()
    assert email not in detail
