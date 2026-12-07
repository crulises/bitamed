"""Schema-qualify the function normalize_label calls.

normalize_label() called immutable_unaccent() without a schema. pg_restore
empties search_path while it rebuilds generated columns, so restoring any
backup failed with "function immutable_unaccent(text) does not exist". A
backup that cannot be restored is not a backup.

CREATE OR REPLACE keeps the signature, so the generated columns that depend on
the function are untouched.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

QUALIFIED = r"""
CREATE OR REPLACE FUNCTION normalize_label(text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS
$$ SELECT regexp_replace(lower(public.immutable_unaccent($1)), '\s+', ' ', 'g') $$;
"""

ORIGINAL = r"""
CREATE OR REPLACE FUNCTION normalize_label(text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS
$$ SELECT regexp_replace(lower(immutable_unaccent($1)), '\s+', ' ', 'g') $$;
"""


def upgrade() -> None:
    op.execute(QUALIFIED)


def downgrade() -> None:
    op.execute(ORIGINAL)
