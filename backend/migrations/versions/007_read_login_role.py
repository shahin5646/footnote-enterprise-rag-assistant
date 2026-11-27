"""Create read-only login role footnote_reader inheriting footnote_api for READ_DATABASE_URL.

Revision ID: 007_read_login_role
Revises: 006_m5_ingestion_jobs_and_cache
Create Date: 2026-11-27 13:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "007_read_login_role"
down_revision: str | None = "006_m5_ingestion_jobs_and_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Provision credential-free footnote_reader inheriting footnote_api with read-only txns."""
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'footnote_reader') THEN
                CREATE ROLE footnote_reader WITH LOGIN INHERIT IN ROLE footnote_api;
            ELSE
                ALTER ROLE footnote_reader WITH LOGIN INHERIT;
                GRANT footnote_api TO footnote_reader;
            END IF;
        END
        $$;
        """
    )
    op.execute("ALTER ROLE footnote_reader SET default_transaction_read_only = on;")


def downgrade() -> None:
    """Remove footnote_reader role and its read-only default cleanly."""
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'footnote_reader') THEN
                ALTER ROLE footnote_reader RESET default_transaction_read_only;
                REVOKE footnote_api FROM footnote_reader;
            END IF;
        END
        $$;
        """
    )
    op.execute("DROP ROLE IF EXISTS footnote_reader;")
