"""Members and invitations of a logbook.

An invitation is bound to an email address and carries a one-time token. The
token is shown once, at creation, and only its hash is stored. To accept, the
caller must be logged in with an account whose email matches the invitation
AND present the token. Both are needed: the token alone is a bearer secret
that may sit in a mail archive, and the email alone is unverified (the
instance does not check that a registrant owns their address yet).

Because of that second point an invitation does not attach itself when the
invited email registers. The invited person registers, logs in and opens the
link. An invitation therefore survives until it is used, revoked or expires
(14 days), whether or not an account exists when it is created.

The token reaches the invitee by mail. Outside production the response also
carries `accept_url` and `token` so the flow can be exercised by hand.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Form,
    HTTPException,
    Request,
    status,
)
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app import mail
from app.audit import AuditAction, record
from app.auth.dependencies import CsrfChecked, CurrentUser, Db, client_ip_hash, require
from app.auth.permissions import AccessContext, Permission, assignable_roles
from app.config import settings
from app.logbooks.locking import lock_as_owner
from app.models.enums import LogbookStatus, MembershipRole
from app.models.identity import UserAccount
from app.models.logbook import Invitation, Logbook, Membership
from app.security import generate_token, hash_token

router = APIRouter(tags=["members"])
accept_router = APIRouter(tags=["invitations"])

INVITATION_TTL = timedelta(hours=settings.invitation_ttl_hours)
_INVALID = "Invitación no válida o vencida."


def _assignable(role: MembershipRole) -> MembershipRole:
    if role not in assignable_roles():
        raise HTTPException(400, "Ese rol no se puede asignar.")
    return role


# -----------------------------------------------------------------------------
# Invitations (owner)
# -----------------------------------------------------------------------------


@router.post("/logbooks/{logbook_id}/invitations", status_code=status.HTTP_201_CREATED)
async def invite(
    logbook_id: uuid.UUID,
    request: Request,
    background: BackgroundTasks,
    db: Db,
    user: CurrentUser,
    access: Annotated[AccessContext, Depends(require(Permission.INVITE_MEMBER))],
    _csrf: CsrfChecked,
    email: Annotated[str, Form(min_length=3, max_length=254)],
    role: Annotated[MembershipRole, Form()] = MembershipRole.VIEWER,
) -> dict:
    email = email.strip().lower()
    if "@" not in email:
        raise HTTPException(400, "Email no válido.")
    _assignable(role)

    already = (
        await db.execute(
            select(Membership.user_id)
            .join(UserAccount, UserAccount.id == Membership.user_id)
            .where(Membership.logbook_id == logbook_id, UserAccount.email == email)
        )
    ).first()
    if already is not None:
        raise HTTPException(409, "Esa persona ya es miembro de la bitácora.")

    now = datetime.now(UTC)
    # One live invitation per email: a new one replaces (revokes) the old.
    await db.execute(
        update(Invitation)
        .where(
            Invitation.logbook_id == logbook_id,
            Invitation.email == email,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )

    token = generate_token(32)
    inv = Invitation(
        logbook_id=logbook_id,
        email=email,
        role=role,
        token_hash=hash_token(token),
        invited_by=access.user_id,
        expires_at=now + INVITATION_TTL,
    )
    db.add(inv)
    await db.flush()
    await record(
        db,
        action=AuditAction.MEMBER_INVITED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="invitation",
        entity_id=inv.id,
        detail={"role": role.value},  # not the email: it is personal data
        ip_hash=client_ip_hash(request),
    )

    logbook = await db.get(Logbook, logbook_id)
    # Runs after the response, therefore after the commit.
    background.add_task(
        mail.send,
        mail.invitation_mail(
            to=email,
            locale=logbook.default_locale,
            inviter=user.display_name,
            role=role.value,
            token=token,
            days=INVITATION_TTL.days,
        ),
    )

    out: dict = {
        "id": str(inv.id),
        "email": email,
        "role": role.value,
        "expires_at": inv.expires_at.isoformat(),
    }
    if not settings.is_production:
        out["accept_url"] = f"{settings.base_url}/invitations/accept?token={token}"
        out["token"] = token
    return out


@router.get("/logbooks/{logbook_id}/invitations")
async def list_invitations(
    logbook_id: uuid.UUID,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.INVITE_MEMBER))],
) -> dict:
    now = datetime.now(UTC)
    rows = (
        await db.execute(
            select(Invitation)
            .where(
                Invitation.logbook_id == logbook_id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now,
            )
            .order_by(Invitation.created_at.desc())
        )
    ).scalars()
    return {
        "invitations": [
            {
                "id": str(i.id),
                "email": i.email,
                "role": i.role.value,
                "expires_at": i.expires_at.isoformat(),
            }
            for i in rows
        ]
    }


@router.delete("/logbooks/{logbook_id}/invitations/{invitation_id}")
async def revoke_invitation(
    logbook_id: uuid.UUID,
    invitation_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.INVITE_MEMBER))],
    _csrf: CsrfChecked,
) -> dict:
    result = await db.execute(
        update(Invitation)
        .where(
            Invitation.id == invitation_id,
            Invitation.logbook_id == logbook_id,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
    )
    if result.rowcount == 0:
        raise HTTPException(404, "No encontrada.")
    await record(
        db,
        action=AuditAction.INVITATION_REVOKED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="invitation",
        entity_id=invitation_id,
        ip_hash=client_ip_hash(request),
    )
    return {"status": "revoked"}


# -----------------------------------------------------------------------------
# Accepting (the invited person)
# -----------------------------------------------------------------------------


@accept_router.post("/invitations/accept")
async def accept_invitation(
    request: Request,
    db: Db,
    user: CurrentUser,
    _csrf: CsrfChecked,
    token: Annotated[str, Form()],
) -> dict:
    now = datetime.now(UTC)
    inv = (
        await db.execute(
            select(Invitation).where(Invitation.token_hash == hash_token(token))
        )
    ).scalar_one_or_none()

    # One answer for every way this can fail (unknown token, expired, revoked,
    # used, someone else's email, logbook no longer active), so the endpoint
    # cannot be used to probe which invitations exist.
    if inv is None or not inv.is_usable(now) or inv.email.lower() != user.email.lower():
        raise HTTPException(404, _INVALID)
    logbook = await db.get(Logbook, inv.logbook_id)
    if logbook is None or logbook.status is not LogbookStatus.ACTIVE:
        raise HTTPException(404, _INVALID)

    # Claim the invitation atomically so two concurrent accepts cannot both win.
    claimed = await db.execute(
        update(Invitation)
        .where(Invitation.id == inv.id, Invitation.accepted_at.is_(None))
        .values(accepted_at=now)
    )
    if claimed.rowcount == 0:
        raise HTTPException(404, _INVALID)

    inserted = await db.execute(
        pg_insert(Membership)
        .values(
            logbook_id=inv.logbook_id,
            user_id=user.id,
            role=inv.role,
            invited_by=inv.invited_by,
            joined_at=now,
        )
        .on_conflict_do_nothing()
    )
    if inserted.rowcount == 0:
        raise HTTPException(409, "Ya sos miembro de esta bitácora.")

    await record(
        db,
        action=AuditAction.INVITATION_ACCEPTED,
        actor_id=user.id,
        logbook_id=inv.logbook_id,
        entity_type="invitation",
        entity_id=inv.id,
        detail={"role": inv.role.value},
        ip_hash=client_ip_hash(request),
    )
    return {
        "status": "joined",
        "logbook_id": str(inv.logbook_id),
        "role": inv.role.value,
    }


# -----------------------------------------------------------------------------
# Members
# -----------------------------------------------------------------------------


@router.get("/logbooks/{logbook_id}/members")
async def list_members(
    logbook_id: uuid.UUID,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.VIEW_LOGBOOK))],
) -> dict:
    rows = (
        await db.execute(
            select(Membership, UserAccount)
            .join(UserAccount, UserAccount.id == Membership.user_id)
            .where(Membership.logbook_id == logbook_id, Membership.joined_at.is_not(None))
            .order_by(Membership.joined_at)
        )
    ).all()
    # Emails are shown only to those who manage membership.
    show_email = access.can(Permission.INVITE_MEMBER)
    return {
        "members": [
            {
                "user_id": str(u.id),
                "display_name": u.display_name,
                "role": m.role.value,
                "joined_at": m.joined_at.isoformat(),
                **({"email": u.email} if show_email else {}),
            }
            for m, u in rows
        ]
    }


async def _target_member(db, logbook_id: uuid.UUID, user_id: uuid.UUID) -> Membership:
    m = await db.get(Membership, (logbook_id, user_id))
    if m is None or m.joined_at is None:
        raise HTTPException(404, "No encontrada.")
    if m.role is MembershipRole.OWNER:
        raise HTTPException(
            400, "El propietario no se modifica así: la propiedad se transfiere."
        )
    return m


@router.patch("/logbooks/{logbook_id}/members/{user_id}")
async def change_role(
    logbook_id: uuid.UUID,
    user_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.CHANGE_MEMBER_ROLE))],
    _csrf: CsrfChecked,
    role: Annotated[MembershipRole, Form()],
) -> dict:
    _assignable(role)
    await lock_as_owner(db, access)
    m = await _target_member(db, logbook_id, user_id)
    previous = m.role
    if previous is not role:
        m.role = role
        await record(
            db,
            action=AuditAction.MEMBER_ROLE_CHANGED,
            actor_id=access.user_id,  # type: ignore[arg-type]
            logbook_id=logbook_id,
            entity_type="membership",
            entity_id=user_id,
            detail={"from": previous.value, "to": role.value},
            ip_hash=client_ip_hash(request),
        )
    return {"status": "ok", "role": role.value}


@router.delete("/logbooks/{logbook_id}/members/{user_id}")
async def remove_member(
    logbook_id: uuid.UUID,
    user_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.REMOVE_MEMBER))],
    _csrf: CsrfChecked,
) -> dict:
    await lock_as_owner(db, access)
    m = await _target_member(db, logbook_id, user_id)
    await db.delete(m)
    await record(
        db,
        action=AuditAction.MEMBER_REMOVED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="membership",
        entity_id=user_id,
        detail={"role": m.role.value},
        ip_hash=client_ip_hash(request),
    )
    return {"status": "removed"}
