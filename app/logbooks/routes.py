"""Logbook endpoints: create, list, read.

Creating a logbook records three things in one transaction: the logbook, its
owner membership, and the data subject's consent. A logbook without consent
would be a third party's health record held with no lawful basis, so the
state "logbook exists, consent does not" must never be observable.

Further endpoints (settings, delete, members, consent changes) are separate
milestones and are not in this file yet.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
import uuid
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from sqlalchemy import select

from app.audit import AuditAction, record
from app.auth.dependencies import CsrfChecked, CurrentUser, Db, client_ip_hash, require
from app.auth.permissions import AccessContext, Permission, assignable_roles
from app.legal import current_legal
from app.models.enums import ConsentCapacity, LegalKind, LogbookStatus, MembershipRole
from app.models.logbook import Logbook, Membership, SubjectConsent

router = APIRouter(tags=["logbooks"])
invitations_router = APIRouter(tags=["invitations"])

_SEXES = {"male", "female", "other", "unknown"}
_BLOOD_TYPES = {"A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"}
_LOCALES = {"es", "pt", "en"}


def make_slug(display_name: str) -> str:
    """URL-safe, unique enough, and not guessable.

    The random suffix means a slug never confirms that a given person has a
    logbook here.
    """
    base = unicodedata.normalize("NFKD", display_name)
    base = base.encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:40] or "bitacora"
    return f"{base}-{secrets.token_hex(4)}"


def _parse_sex(value: str) -> str | None:
    sex = value.strip().lower() or None
    if sex is not None and sex not in _SEXES:
        raise HTTPException(400, "Valor de sexo no válido.")
    return sex


def _parse_blood(value: str) -> str | None:
    blood = value.strip().upper() or None
    if blood is not None and blood not in _BLOOD_TYPES:
        raise HTTPException(400, "Grupo sanguíneo no válido.")
    return blood


def _parse_birth(value: str) -> date | None:
    if not value.strip():
        return None
    try:
        birth = date.fromisoformat(value.strip())
    except ValueError:
        raise HTTPException(400, "Fecha de nacimiento no válida (AAAA-MM-DD).") from None
    if birth > datetime.now(UTC).date():
        raise HTTPException(400, "La fecha de nacimiento no puede ser futura.")
    return birth


def _logbook_summary(logbook: Logbook, role: MembershipRole) -> dict:
    return {
        "id": str(logbook.id),
        "slug": logbook.slug,
        "display_name": logbook.display_name,
        "status": logbook.status.value,
        "role": role.value,
    }


@router.post("/logbooks", status_code=status.HTTP_201_CREATED)
async def create_logbook(
    request: Request,
    db: Db,
    user: CurrentUser,
    _csrf: CsrfChecked,
    display_name: Annotated[str, Form(min_length=1, max_length=80)],
    patient_given_name: Annotated[str, Form(min_length=1, max_length=120)],
    patient_family_name: Annotated[str, Form(min_length=1, max_length=120)],
    accept_consent: Annotated[bool, Form()] = False,
    capacity: Annotated[ConsentCapacity, Form()] = ConsentCapacity.SELF,
    representative_note: Annotated[str, Form(max_length=500)] = "",
    patient_birth_date: Annotated[str, Form()] = "",
    patient_sex: Annotated[str, Form()] = "",
    blood_type: Annotated[str, Form()] = "",
    default_locale: Annotated[str, Form()] = "es",
) -> dict:
    # No patient_national_id parameter on purpose: we do not collect it (see
    # docs/security/national-id-storage.md).
    if not accept_consent:
        raise HTTPException(
            400,
            "Hace falta el consentimiento del titular (o de su representante legal).",
        )
    if capacity is ConsentCapacity.LEGAL_REPRESENTATIVE and not representative_note.strip():
        raise HTTPException(
            400, "Indicá en qué calidad actuás como representante legal."
        )
    if default_locale not in _LOCALES:
        raise HTTPException(400, "Idioma no soportado.")
    sex = _parse_sex(patient_sex)
    blood = _parse_blood(blood_type)
    birth = _parse_birth(patient_birth_date)

    consent_text = await current_legal(db, LegalKind.SUBJECT_CONSENT, default_locale)
    given = patient_given_name.strip()
    family = patient_family_name.strip()
    now = datetime.now(UTC)

    logbook = Logbook(
        slug=make_slug(display_name),
        display_name=display_name.strip(),
        patient_given_name=given,
        patient_family_name=family,
        patient_birth_date=birth,
        patient_sex=sex,
        blood_type=blood,
        default_locale=default_locale,
        status=LogbookStatus.ACTIVE,
        created_by=user.id,
    )
    db.add(logbook)
    await db.flush()  # the id is needed by the rows below

    db.add(
        Membership(
            logbook_id=logbook.id,
            user_id=user.id,
            role=MembershipRole.OWNER,
            invited_by=None,
            joined_at=now,
        )
    )
    db.add(
        SubjectConsent(
            logbook_id=logbook.id,
            legal_document_id=consent_text.id,
            subject_name=f"{given} {family}",
            capacity=capacity,
            representative_note=representative_note.strip() or None,
            granted_by_user_id=user.id,
        )
    )

    ip = client_ip_hash(request)
    await record(
        db,
        action=AuditAction.LOGBOOK_CREATED,
        actor_id=user.id,
        logbook_id=logbook.id,
        entity_type="logbook",
        entity_id=logbook.id,
        ip_hash=ip,
    )
    await record(
        db,
        action=AuditAction.CONSENT_GRANTED,
        actor_id=user.id,
        logbook_id=logbook.id,
        entity_type="logbook",
        entity_id=logbook.id,
        detail={
            "capacity": capacity.value,
            "legal_document_id": str(consent_text.id),
            "legal_version": consent_text.version,
        },
        ip_hash=ip,
    )
    return _logbook_summary(logbook, MembershipRole.OWNER)


@router.get("/logbooks")
async def list_logbooks(db: Db, user: CurrentUser) -> dict:
    """Only the logbooks the caller has joined. Pending invitations are not
    memberships and do not appear here."""
    rows = (
        await db.execute(
            select(Logbook, Membership.role)
            .join(Membership, Membership.logbook_id == Logbook.id)
            .where(Membership.user_id == user.id, Membership.joined_at.is_not(None))
            .order_by(Logbook.display_name)
        )
    ).all()
    return {"logbooks": [_logbook_summary(lb, role) for lb, role in rows]}


@router.get("/logbooks/{logbook_id}")
async def get_logbook(
    logbook_id: uuid.UUID,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.VIEW_LOGBOOK))],
) -> dict:
    logbook = await db.get(Logbook, logbook_id)
    if logbook is None:  # pragma: no cover - membership implies existence
        raise HTTPException(404, "No encontrada.")
    consent = (
        await db.execute(
            select(SubjectConsent).where(
                SubjectConsent.logbook_id == logbook_id,
                SubjectConsent.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    return {
        **_logbook_summary(logbook, access.role),
        "patient": {
            "given_name": logbook.patient_given_name,
            "family_name": logbook.patient_family_name,
            "birth_date": logbook.patient_birth_date.isoformat()
            if logbook.patient_birth_date
            else None,
            "sex": logbook.patient_sex,
            "blood_type": logbook.blood_type,
        },
        "default_locale": logbook.default_locale,
        "writable": logbook.is_writable,
        "consent": {
            "active": consent is not None,
            "capacity": consent.capacity.value if consent else None,
            "granted_at": consent.granted_at.isoformat() if consent else None,
        },
        "permissions": sorted(p.value for p in access.granted()),
        "assignable_roles": [r.value for r in assignable_roles()]
        if access.can(Permission.INVITE_MEMBER)
        else [],
    }


@router.patch("/logbooks/{logbook_id}")
async def update_logbook(
    logbook_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.EDIT_LOGBOOK_SETTINGS))],
    _csrf: CsrfChecked,
    display_name: Annotated[str | None, Form(min_length=1, max_length=80)] = None,
    patient_given_name: Annotated[str | None, Form(min_length=1, max_length=120)] = None,
    patient_family_name: Annotated[str | None, Form(min_length=1, max_length=120)] = None,
    patient_birth_date: Annotated[str | None, Form()] = None,
    patient_sex: Annotated[str | None, Form()] = None,
    blood_type: Annotated[str | None, Form()] = None,
    default_locale: Annotated[str | None, Form()] = None,
) -> dict:
    """Change only the fields that were sent. An empty value on an optional
    field (birth date, sex, blood type) clears it."""
    logbook = await db.get(Logbook, logbook_id)
    if logbook is None:  # pragma: no cover - membership implies existence
        raise HTTPException(404, "No encontrada.")

    changed: list[str] = []

    def _set(field: str, value) -> None:
        if getattr(logbook, field) != value:
            setattr(logbook, field, value)
            changed.append(field)

    if display_name is not None:
        _set("display_name", display_name.strip())
    if patient_given_name is not None:
        _set("patient_given_name", patient_given_name.strip())
    if patient_family_name is not None:
        _set("patient_family_name", patient_family_name.strip())
    if patient_birth_date is not None:
        _set("patient_birth_date", _parse_birth(patient_birth_date))
    if patient_sex is not None:
        _set("patient_sex", _parse_sex(patient_sex))
    if blood_type is not None:
        _set("blood_type", _parse_blood(blood_type))
    if default_locale is not None:
        if default_locale not in _LOCALES:
            raise HTTPException(400, "Idioma no soportado.")
        _set("default_locale", default_locale)

    if changed:
        # Field names only. The values are clinical identity data and the
        # audit log is append-only: whatever goes in stays there.
        await record(
            db,
            action=AuditAction.LOGBOOK_SETTINGS_CHANGED,
            actor_id=access.user_id,  # type: ignore[arg-type]
            logbook_id=logbook_id,
            entity_type="logbook",
            entity_id=logbook_id,
            detail={"fields": changed},
            ip_hash=client_ip_hash(request),
        )
    return {"status": "ok", "changed": changed}


@router.delete("/logbooks/{logbook_id}")
async def delete_logbook(
    logbook_id: uuid.UUID,
    request: Request,
    db: Db,
    access: Annotated[AccessContext, Depends(require(Permission.DELETE_LOGBOOK))],
    _csrf: CsrfChecked,
    confirm_name: Annotated[str, Form()],
) -> dict:
    """Permanent. Members, consent and (later) every record of the logbook go
    with it through ON DELETE CASCADE. The caller must type the logbook's
    display name, so a stray request cannot destroy it."""
    logbook = await db.get(Logbook, logbook_id)
    if logbook is None:  # pragma: no cover - membership implies existence
        raise HTTPException(404, "No encontrada.")
    if confirm_name.strip() != logbook.display_name:
        raise HTTPException(
            400, "El nombre escrito no coincide con el de la bitácora."
        )

    # The audit row outlives the logbook: its logbook_id is set to NULL by the
    # foreign key, so the identifying facts go into entity_id and detail. The
    # display name is not recorded; it names a person.
    await record(
        db,
        action=AuditAction.LOGBOOK_DELETED,
        actor_id=access.user_id,  # type: ignore[arg-type]
        logbook_id=logbook_id,
        entity_type="logbook",
        entity_id=logbook_id,
        detail={"slug": logbook.slug, "status": logbook.status.value},
        ip_hash=client_ip_hash(request),
    )
    await db.flush()
    await db.delete(logbook)
    return {"status": "deleted"}
