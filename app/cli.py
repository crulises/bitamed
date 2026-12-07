"""Operator commands. Run inside the app container, normally via the Makefile.

    python -m app.cli legal                 load the legal texts in db/legal/
    python -m app.cli admin EMAIL           create or promote an instance admin
    python -m app.cli demo                  load fake data for local testing

Everything here is idempotent: running a command twice leaves the same state.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import random
import sys
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import select, text

from app.audit import AuditAction, record
from app.config import settings
from app.db import async_session, engine
from app.models.enums import LegalKind, UserStatus
from app.models.identity import LegalDocument, UserAccount
from app.security import hash_password, password_problems

LEGAL_DIR = Path(__file__).resolve().parent.parent / "db" / "legal"
LEGAL_VERSION = "0.1.0"
LANGS = ("es", "pt", "en")

# Local-only credential for the fake accounts. Never used outside development:
# `demo` refuses to run in production.
DEMO_PASSWORD = "demo-password-123"
DEMO_DOMAIN = "example.test"


# --- legal -------------------------------------------------------------------


async def load_legal() -> int:
    created = 0
    async with async_session() as db:
        for kind in LegalKind:
            for lang in LANGS:
                path = LEGAL_DIR / f"{kind.value}.{lang}.md"
                if not path.exists():
                    print(f"missing {path.name}", file=sys.stderr)
                    continue
                exists = (
                    await db.execute(
                        select(LegalDocument.id).where(
                            LegalDocument.kind == kind,
                            LegalDocument.lang == lang,
                            LegalDocument.version == LEGAL_VERSION,
                        )
                    )
                ).scalar_one_or_none()
                if exists is not None:
                    # Published texts are immutable: a changed text is a new
                    # version, never an edit of this row.
                    continue
                body = path.read_text()
                db.add(
                    LegalDocument(
                        kind=kind,
                        lang=lang,
                        version=LEGAL_VERSION,
                        effective_from=datetime.now(UTC),
                        body_md=body,
                        content_hash=hashlib.sha256(body.encode()).hexdigest(),
                    )
                )
                created += 1
        await db.commit()
    print(f"legal texts: {created} inserted, version {LEGAL_VERSION}")
    return created


# --- admin -------------------------------------------------------------------


async def create_admin(email: str, name: str | None, password: str | None) -> None:
    email = email.strip().lower()
    async with async_session() as db:
        user = (
            await db.execute(select(UserAccount).where(UserAccount.email == email))
        ).scalar_one_or_none()

        if user is None:
            if password is None:
                password = getpass.getpass("Password: ")
                if password != getpass.getpass("Repeat: "):
                    sys.exit("Passwords do not match.")
            problems = password_problems(password)
            if problems:
                sys.exit(" ".join(problems))
            user = UserAccount(
                email=email,
                password_hash=hash_password(password),
                display_name=name or email.split("@")[0],
                locale=settings.default_locale,
                timezone=settings.default_timezone,
                status=UserStatus.ACTIVE,
                is_instance_admin=True,
            )
            db.add(user)
            await db.flush()
            await record(
                db,
                action=AuditAction.USER_REGISTERED,
                actor_id=user.id,
                entity_type="user_account",
                entity_id=user.id,
                detail={"via": "cli", "instance_admin": True},
            )
            print(f"admin created: {email}")
        else:
            user.is_instance_admin = True
            user.status = UserStatus.ACTIVE
            print(f"admin promoted: {email} (password unchanged)")
        await db.commit()


# --- demo --------------------------------------------------------------------

DEMO_USERS = [
    ("demo-admin", "Demo Admin", True, None),
    ("demo-owner", "Demo Owner", False, "owner"),
    ("demo-editor", "Demo Editor", False, "editor"),
    ("demo-commenter", "Demo Commenter", False, "commenter"),
    ("demo-viewer", "Demo Viewer", False, "viewer"),
]
DEMO_SLUG = "demo-roberto-ejemplo"


async def load_demo() -> None:
    if settings.is_production:
        sys.exit("demo data is for development only.")

    async with async_session() as db:
        if (
            await db.execute(text("SELECT 1 FROM logbook WHERE slug = :s"), {"s": DEMO_SLUG})
        ).first():
            print("demo data already loaded (use `make demo-reset` for a clean start)")
            return

        consent_doc = (
            await db.execute(
                select(LegalDocument.id).where(
                    LegalDocument.kind == LegalKind.SUBJECT_CONSENT,
                    LegalDocument.lang == "es",
                )
            )
        ).scalar_one_or_none()
        if consent_doc is None:
            sys.exit("no legal texts yet: run `make bootstrap` first.")

        pw = hash_password(DEMO_PASSWORD)
        ids: dict[str, uuid.UUID] = {}
        for alias, display, is_admin, _role in DEMO_USERS:
            ids[alias] = (
                await db.execute(
                    text(
                        "INSERT INTO user_account (email, password_hash, display_name, "
                        "status, is_instance_admin, locale, timezone) VALUES "
                        "(:e, :p, :n, 'active', :a, 'es', :tz) "
                        "ON CONFLICT (email) DO UPDATE SET display_name = EXCLUDED.display_name "
                        "RETURNING id"
                    ),
                    {
                        "e": f"{alias}@{DEMO_DOMAIN}",
                        "p": pw,
                        "n": display,
                        "a": is_admin,
                        "tz": settings.default_timezone,
                    },
                )
            ).scalar_one()

        owner = ids["demo-owner"]
        editor = ids["demo-editor"]
        logbook = (
            await db.execute(
                text(
                    "INSERT INTO logbook (slug, display_name, patient_given_name, "
                    "patient_family_name, patient_birth_date, created_by) "
                    "VALUES (:s, 'Roberto Ejemplo', 'Roberto', 'Ejemplo', '1950-03-14', :o) "
                    "RETURNING id"
                ),
                {"s": DEMO_SLUG, "o": owner},
            )
        ).scalar_one()

        for alias, _d, _a, role in DEMO_USERS:
            if role:
                await db.execute(
                    text(
                        "INSERT INTO membership (logbook_id, user_id, role, invited_by, joined_at) "
                        "VALUES (:l, :u, :r, :o, now())"
                    ),
                    {"l": logbook, "u": ids[alias], "r": role, "o": owner},
                )

        await db.execute(
            text(
                "INSERT INTO subject_consent (logbook_id, legal_document_id, subject_name, "
                "capacity, granted_by_user_id) VALUES (:l, :d, 'Roberto Ejemplo', 'self', :o)"
            ),
            {"l": logbook, "d": consent_doc, "o": owner},
        )

        analytes = {
            code: aid
            for code, aid in (
                await db.execute(text("SELECT code, id FROM analyte"))
            ).all()
        }
        if "creatinine_serum" not in analytes:
            sys.exit("analytes not loaded: run `make seed` first.")

        today = date.today()

        async def observation(code, day, value, *, unit, factor=1, lo=None, hi=None, **extra):
            await db.execute(
                text(
                    "INSERT INTO observation (logbook_id, analyte_id, effective_date, "
                    "effective_time, value_numeric, unit_reported, value_canonical, ref_low, "
                    "ref_high, entry_mode, status, confirmed_by, confirmed_at, created_by, "
                    "reading_group_id, context_code, reported_by_name) VALUES "
                    "(:l, :a, :d, :t, :v, :u, :c, :lo, :hi, :m, :s, :cb, :ca, :by, :g, "
                    "CAST(:ctx AS observation_context), :rb)"
                ),
                {
                    "l": logbook,
                    "a": analytes[code],
                    "d": day,
                    "t": extra.get("time"),
                    "v": value,
                    "u": unit,
                    "c": round(value * factor, 3),
                    "lo": lo,
                    "hi": hi,
                    "m": extra.get("mode", "manual"),
                    "s": extra.get("status", "confirmed"),
                    "cb": owner if extra.get("status", "confirmed") == "confirmed" else None,
                    "ca": datetime.now(UTC) if extra.get("status", "confirmed") == "confirmed" else None,
                    "by": editor,
                    "g": extra.get("group"),
                    "ctx": extra.get("context", "unspecified"),
                    "rb": extra.get("reported_by"),
                },
            )

        # Lab series across two labs that print different reference ranges.
        series = [(700, 1.10, 0.7, 1.3), (520, 1.18, 0.7, 1.3), (330, 1.25, 0.7, 1.3),
                  (210, 1.31, 0.6, 1.2), (110, 1.38, 0.6, 1.2), (40, 1.42, 0.6, 1.2)]
        for days_ago, value, lo, hi in series:
            await observation(
                "creatinine_serum", today - timedelta(days=days_ago), value,
                unit="mg/dL", factor=88.42, lo=lo, hi=hi,
            )
        # One value as the OCR would hand it over: waits in the review queue.
        await observation(
            "creatinine_serum", today - timedelta(days=5), 1.45, unit="mg/dL",
            factor=88.42, lo=0.6, hi=1.2, mode="extracted", status="unconfirmed",
        )

        rng = random.Random(7)
        for i in range(14):
            day = today - timedelta(days=13 - i)
            for hour in (8, 20):
                group = uuid.uuid4()
                sys_v, dia_v = rng.randint(118, 142), rng.randint(72, 90)
                for code, val in (("systolic_bp", sys_v), ("diastolic_bp", dia_v)):
                    await observation(
                        code, day, val, unit="mm[Hg]", time=time(hour, rng.randint(0, 30)),
                        group=group, context="seated", reported_by="Roberto",
                    )

        for i in range(10):
            day = today - timedelta(days=9 - i)
            await observation(
                "glucose_fasting", day, rng.randint(88, 112), unit="mg/dL", factor=0.0555,
                time=time(7, 15), context="fasting", reported_by="Roberto",
            )

        episode = (
            await db.execute(
                text(
                    "INSERT INTO episode (logbook_id, title, summary, state, severity, "
                    "started_at, created_by) VALUES (:l, 'Internación de prueba', "
                    "'Datos inventados para desarrollo.', 'monitoring', 'minor', :s, :o) "
                    "RETURNING id"
                ),
                {"l": logbook, "s": datetime.now(UTC) - timedelta(days=3), "o": editor},
            )
        ).scalar_one()
        for days_ago, body, state, sev in (
            (3, "Ingresó para estudios.", "open", "minor"),
            (2, "Se realizaron análisis de laboratorio.", None, None),
            (1, "Pasa a seguimiento.", "monitoring", None),
        ):
            await db.execute(
                text(
                    "INSERT INTO episode_update (episode_id, body_md, new_state, new_severity, "
                    "posted_by, posted_at) VALUES (:e, :b, CAST(:s AS episode_state), "
                    "CAST(:v AS episode_severity), :p, :t)"
                ),
                {"e": episode, "b": body, "s": state, "v": sev, "p": editor,
                 "t": datetime.now(UTC) - timedelta(days=days_ago)},
            )

        for kind, body, sev, days_ago in (
            ("symptom", "Mareo leve al levantarse.", 3, 4),
            ("note", "Durmió bien.", None, 2),
            ("medication_missed", "Se olvidó la dosis de la noche.", None, 1),
        ):
            await db.execute(
                text(
                    "INSERT INTO journal_entry (logbook_id, kind, occurred_at, body, severity, "
                    "created_by) VALUES (:l, CAST(:k AS journal_kind), :t, :b, :s, :c)"
                ),
                {"l": logbook, "k": kind, "t": datetime.now(UTC) - timedelta(days=days_ago),
                 "b": body, "s": sev, "c": editor},
            )

        await db.commit()
    print(
        f"demo data loaded. Accounts: demo-{{admin,owner,editor,commenter,viewer}}@{DEMO_DOMAIN}, "
        f"password: {DEMO_PASSWORD}"
    )


def create_buckets() -> None:
    """Create the object-storage buckets (idempotent). Works on any S3 API."""
    import os

    import boto3
    from botocore.exceptions import ClientError

    s3 = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name=os.environ.get("S3_REGION", "us-east-1"),
    )
    for name in (os.environ["S3_BUCKET_ORIGINALS"], os.environ["S3_BUCKET_DERIVED"]):
        try:
            s3.create_bucket(Bucket=name)
            print(f"bucket created: {name}")
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                raise
            print(f"bucket exists: {name}")


# --- entry point -------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("legal")
    a = sub.add_parser("admin")
    a.add_argument("email")
    a.add_argument("--name")
    a.add_argument("--password")
    sub.add_parser("demo")
    sub.add_parser("buckets")
    args = parser.parse_args()

    if args.command == "buckets":
        create_buckets()
        return

    async def run() -> None:
        try:
            if args.command == "legal":
                await load_legal()
            elif args.command == "admin":
                await create_admin(args.email, args.name, args.password)
            elif args.command == "demo":
                await load_demo()
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
