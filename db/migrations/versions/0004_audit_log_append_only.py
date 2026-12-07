"""Enforce at the database level that audit_log is append-only.

Until now "append-only" was a comment. A trigger makes it true for every
client, including a future bug in the application.

One UPDATE is allowed: clearing logbook_id when a logbook is deleted. The
foreign key is ON DELETE SET NULL, and Postgres performs that as an UPDATE on
audit_log, so blocking all updates would make logbooks undeletable. The
exemption is exact: logbook_id goes from a value to NULL and every other
column is unchanged.

Limits: a database superuser can still disable the trigger. That is outside
what a trigger can defend against; the mitigation is that the application
connects with a role that is not a superuser in production.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-28

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SQL = r"""
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND OLD.logbook_id IS NOT NULL
       AND NEW.logbook_id IS NULL
       AND (to_jsonb(NEW) - 'logbook_id') = (to_jsonb(OLD) - 'logbook_id') THEN
        RETURN NEW;   -- ON DELETE SET NULL from logbook
    END IF;
    RAISE EXCEPTION 'audit_log is append-only (% rejected)', TG_OP
        USING ERRCODE = 'restrict_violation';
END $$;

CREATE TRIGGER audit_log_no_update_delete
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();

CREATE TRIGGER audit_log_no_truncate
    BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only();
"""


def upgrade() -> None:
    op.execute(SQL)


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER audit_log_no_truncate ON audit_log;
        DROP TRIGGER audit_log_no_update_delete ON audit_log;
        DROP FUNCTION audit_log_append_only();
        """
    )
