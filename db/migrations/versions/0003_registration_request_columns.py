"""Real columns for what a pending registration carries.

The password hash, locale and accepted terms version used to travel inside
registration_request.note as bracketed markers that approval parsed back out.
note is user-controlled free text, so a signup could forge those markers.

The CHECK ties the stored hash to the pending state: a reviewed request must
not keep a password hash around, and a pending one must have it.

Fails if registration_request already holds rows, on purpose: legal_document
is empty until the bootstrap script runs, so registration could not have
succeeded and there should be nothing to migrate.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SQL = r"""
ALTER TABLE registration_request
    ADD COLUMN password_hash       text,
    ADD COLUMN locale              text NOT NULL DEFAULT 'es',
    ADD COLUMN terms_document_id   uuid NOT NULL REFERENCES legal_document(id),
    ADD COLUMN ip_hash             text,
    ADD CONSTRAINT registration_request_hash_while_pending_ck
        CHECK ((reviewed_at IS NULL) = (password_hash IS NOT NULL));
"""


def upgrade() -> None:
    op.execute(SQL)


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE registration_request
            DROP CONSTRAINT registration_request_hash_while_pending_ck,
            DROP COLUMN password_hash,
            DROP COLUMN locale,
            DROP COLUMN terms_document_id,
            DROP COLUMN ip_hash;
        """
    )
