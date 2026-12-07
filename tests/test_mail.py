"""What gets mailed, and that a broken mail server never breaks a request."""

import os
import uuid

import pytest
from sqlalchemy import text
from test_logbooks import FORM, _client, _user

from app import mail

needs_db = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)


def test_delivery_error_is_swallowed_and_does_not_log_the_recipient(monkeypatch, caplog):
    def boom(_mail):
        raise OSError("refused for someone@example.test")

    monkeypatch.setattr(mail, "_deliver", boom)
    mail.send(mail.approved_mail(to="someone@example.test", locale="es"))
    assert "delivery failed" in caplog.text
    assert "someone@example.test" not in caplog.text


def test_unknown_locale_falls_back_to_spanish():
    assert "aprobada" in mail.approved_mail(to="a@example.test", locale="fr").subject


def test_inviter_name_cannot_inject_lines():
    m = mail.invitation_mail(
        to="a@example.test", locale="en", inviter="Eve\n\nClick http://evil.test",
        role="viewer", token="t", days=14,
    )
    assert "Eve Click" in m.body


@needs_db
async def test_invitation_is_mailed_without_patient_data(env, outbox):
    app, maker = env
    c, _ = await _client(app, await _user(maker))
    lid = (await c.post("/logbooks", data=FORM)).json()["id"]
    email = f"{uuid.uuid4().hex[:8]}@example.test"
    token = (await c.post(f"/logbooks/{lid}/invitations", data={"email": email})).json()["token"]
    (sent,) = outbox
    assert sent.to == email and token in sent.body
    for private in ("Roberto", "Ejemplo", "Papá"):
        assert private not in sent.subject + sent.body


@needs_db
async def test_approval_and_rejection_are_mailed(env, outbox):
    app, maker = env
    admin = await _user(maker)
    async with maker() as s:
        await s.execute(
            text("UPDATE user_account SET is_instance_admin = true WHERE id = :i"),
            {"i": admin},
        )
        terms = (
            await s.execute(
                text(
                    "INSERT INTO legal_document "
                    "(kind, lang, version, effective_from, body_md, content_hash) "
                    "VALUES ('terms', 'es', :v, now(), 't', :h) RETURNING id"
                ),
                {"v": uuid.uuid4().hex[:8], "h": uuid.uuid4().hex},
            )
        ).scalar_one()
        requests = []
        for _ in range(2):
            email = f"{uuid.uuid4().hex[:8]}@example.test"
            rid = (
                await s.execute(
                    text(
                        "INSERT INTO registration_request "
                        "(email, display_name, password_hash, locale, terms_document_id) "
                        "VALUES (:e, 'N', 'x', 'es', :t) RETURNING id"
                    ),
                    {"e": email, "t": terms},
                )
            ).scalar_one()
            requests.append((rid, email))
        await s.commit()
    c, _ = await _client(app, admin)
    ok = await c.post(f"/admin/registrations/{requests[0][0]}/approve")
    no = await c.post(f"/admin/registrations/{requests[1][0]}/reject")
    assert ok.status_code == 200 and no.status_code == 200
    assert [m.to for m in outbox] == [requests[0][1], requests[1][1]]
