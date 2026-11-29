"""Lookup of the current version of a legal text."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select

from app.models.enums import LegalKind
from app.models.identity import LegalDocument


async def current_legal(db, kind: LegalKind, lang: str) -> LegalDocument:
    """Latest effective version of a legal text, falling back to Spanish."""
    stmt = (
        select(LegalDocument)
        .where(
            LegalDocument.kind == kind,
            LegalDocument.lang == lang,
            LegalDocument.effective_from <= datetime.now(UTC),
        )
        .order_by(LegalDocument.effective_from.desc())
        .limit(1)
    )
    doc = (await db.execute(stmt)).scalar_one_or_none()
    if doc is None and lang != "es":
        return await current_legal(db, kind, "es")
    if doc is None:
        raise HTTPException(500, "No hay términos publicados. Cargá la versión inicial.")
    return doc
