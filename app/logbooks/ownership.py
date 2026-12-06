"""Ownership transfer.

A logbook has exactly one owner (partial unique index membership_single_owner_uq).
The transfer demotes the current owner and promotes an existing member in one
transaction, under a lock on the logbook row. The order matters: the index is
checked row by row, so the old owner has to be demoted first.

The previous owner stays on as editor; the new owner can lower or remove that.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request

from app.audit import AuditAction, record
from app.auth.dependencies import CsrfChecked, Db, client_ip_hash, require
from app.auth.permissions import AccessContext, Permission
from app.logbooks.locking import lock_as_owner
from app.models.enums import MembershipRole
from app.models.identity import UserAccount
from app.models.logbook import Membership

router = APIRouter(tags=["ownership"])


@router.post("/logbooks/{logbook_id}/transfer-ownership")
async def transfer_ownership(
    logbook_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.TRANSFER_OWNERSHIP))],
    _csrf: CsrfChecked,
    new_owner_id: Annotated[uuid.UUID, Form()],
    confirm_name: Annotated[str, Form()],
) -> dict:
    """The caller cannot undo this: only the new owner can transfer it back."""
    logbook = await lock_as_owner(db, access)
    if confirm_name.strip() != logbook.display_name:
        raise HTTPException(400, "El nombre escrito no coincide con el de la bitácora.")
    if new_owner_id == access.user_id:
        raise HTTPException(400, "Ya sos el propietario.")

    target = await db.get(
        Membership, (logbook_id, new_owner_id), with_for_update=True, populate_existing=True
    )
    if target is None or target.joined_at is None:
        raise HTTPException(400, "El nuevo propietario tiene que ser miembro de la bitácora.")
    account = await db.get(UserAccount, new_owner_id)
    if account is None or not account.can_log_in:
        raise HTTPException(400, "Esa cuenta no está activa.")

    current = await db.get(Membership, (logbook_id, access.user_id), populate_existing=True)
    previous_role = target.role
    current.role = MembershipRole.EDITOR
    await db.flush()
    target.role = MembershipRole.OWNER
    await db.flush()

    await record(
        db,
        action=AuditAction.OWNERSHIP_TRANSFERRED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="membership",
        entity_id=new_owner_id,
        detail={
            "from_user": str(access.user_id),
            "to_user": str(new_owner_id),
            "previous_role": previous_role.value,
        },
        ip_hash=client_ip_hash(request),
    )
    return {"status": "transferred", "owner_id": str(new_owner_id), "your_role": "editor"}
