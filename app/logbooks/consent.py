"""The data subject's consent: history, revocation and granting it again.

Revoking is immediate and has two effects that live in the database, not
here: a trigger on subject_consent kills every active share and flips the
logbook to consent_revoked. From then on the permission matrix keeps the
logbook readable and exportable but not writable.

Consent rows are never edited back to life. Granting again inserts a new row
against the legal text in force at that moment, so the history shows exactly
which text covered which period.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from sqlalchemy import select

from app.audit import AuditAction, record
from app.auth.dependencies import CsrfChecked, Db, client_ip_hash, require
from app.auth.permissions import AccessContext, Permission
from app.legal import current_legal
from app.models.enums import ConsentCapacity, LegalKind, LogbookStatus
from app.models.logbook import Logbook, SubjectConsent

router = APIRouter(tags=["consent"])


async def _locked_logbook(db, logbook_id: uuid.UUID) -> Logbook:
    """Row lock, so that a revoke and a grant cannot interleave."""
    logbook = await db.get(Logbook, logbook_id, with_for_update=True)
    if logbook is None:  # pragma: no cover - membership implies existence
        raise HTTPException(404, "No encontrada.")
    return logbook


async def _active_consent(db, logbook_id: uuid.UUID) -> SubjectConsent | None:
    return (
        await db.execute(
            select(SubjectConsent).where(
                SubjectConsent.logbook_id == logbook_id,
                SubjectConsent.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()


@router.get("/logbooks/{logbook_id}/consent")
async def consent_history(
    logbook_id: uuid.UUID,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.MANAGE_CONSENT))],
) -> dict:
    rows = (
        await db.execute(
            select(SubjectConsent)
            .where(SubjectConsent.logbook_id == logbook_id)
            .order_by(SubjectConsent.granted_at.desc())
        )
    ).scalars()
    return {
        "history": [
            {
                "id": str(c.id),
                "subject_name": c.subject_name,
                "capacity": c.capacity.value,
                "representative_note": c.representative_note,
                "granted_at": c.granted_at.isoformat(),
                "revoked_at": c.revoked_at.isoformat() if c.revoked_at else None,
                "revocation_note": c.revocation_note,
            }
            for c in rows
        ]
    }


@router.post("/logbooks/{logbook_id}/consent/revoke")
async def revoke_consent(
    logbook_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.MANAGE_CONSENT))],
    _csrf: CsrfChecked,
    note: Annotated[str, Form(max_length=500)] = "",
) -> dict:
    logbook = await _locked_logbook(db, logbook_id)
    consent = await _active_consent(db, logbook_id)
    if consent is None:
        raise HTTPException(409, "No hay un consentimiento vigente.")

    consent.revoked_at = datetime.now(UTC)
    consent.revocation_note = note.strip() or None
    await db.flush()  # fires the trigger: shares revoked, status changed
    await db.refresh(logbook)

    # The note stays on the consent row. It is free text that may mention
    # health matters, so it does not go into the append-only log.
    await record(
        db,
        action=AuditAction.CONSENT_REVOKED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="subject_consent",
        entity_id=consent.id,
        ip_hash=client_ip_hash(request),
    )
    return {"status": "revoked", "logbook_status": logbook.status.value}


@router.post("/logbooks/{logbook_id}/consent", status_code=status.HTTP_201_CREATED)
async def grant_consent(
    logbook_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.MANAGE_CONSENT))],
    _csrf: CsrfChecked,
    accept_consent: Annotated[bool, Form()] = False,
    capacity: Annotated[ConsentCapacity, Form()] = ConsentCapacity.SELF,
    representative_note: Annotated[str, Form(max_length=500)] = "",
) -> dict:
    if not accept_consent:
        raise HTTPException(
            400,
            "Hace falta el consentimiento del titular (o de su representante legal).",
        )
    if capacity is ConsentCapacity.LEGAL_REPRESENTATIVE and not representative_note.strip():
        raise HTTPException(400, "Indicá en qué calidad actuás como representante legal.")

    logbook = await _locked_logbook(db, logbook_id)
    if await _active_consent(db, logbook_id) is not None:
        raise HTTPException(409, "Ya hay un consentimiento vigente.")

    text = await current_legal(db, LegalKind.SUBJECT_CONSENT, logbook.default_locale)
    consent = SubjectConsent(
        logbook_id=logbook_id,
        legal_document_id=text.id,
        subject_name=f"{logbook.patient_given_name} {logbook.patient_family_name}",
        capacity=capacity,
        representative_note=representative_note.strip() or None,
        granted_by_user_id=access.user_id,
    )
    db.add(consent)
    # Shares killed by the revocation stay dead. Only writing is restored.
    if logbook.status is LogbookStatus.CONSENT_REVOKED:
        logbook.status = LogbookStatus.ACTIVE
    await db.flush()

    await record(
        db,
        action=AuditAction.CONSENT_GRANTED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="subject_consent",
        entity_id=consent.id,
        detail={
            "capacity": capacity.value,
            "legal_document_id": str(text.id),
            "legal_version": text.version,
        },
        ip_hash=client_ip_hash(request),
    )
    return {"status": "granted", "logbook_status": logbook.status.value}
