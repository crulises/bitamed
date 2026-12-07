"""Row locks for operations that an ownership transfer could race with."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import select

from app.auth.permissions import AccessContext
from app.models.enums import MembershipRole
from app.models.logbook import Logbook, Membership


async def lock_as_owner(db, access: AccessContext) -> Logbook:
    """Lock the logbook row, then confirm the caller is still its owner.

    The permission check ran before the lock. Without reading the role again, a
    request that started before an ownership transfer could still delete the
    logbook or remove its new owner after the transfer committed.
    """
    logbook = await db.get(
        Logbook, access.logbook_id, with_for_update=True, populate_existing=True
    )
    if logbook is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontrada.")
    role = (
        await db.execute(
            select(Membership.role).where(
                Membership.logbook_id == access.logbook_id,
                Membership.user_id == access.user_id,
            )
        )
    ).scalar_one_or_none()
    if role is not MembershipRole.OWNER:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Ya no sos el propietario de esta bitácora."
        )
    return logbook
