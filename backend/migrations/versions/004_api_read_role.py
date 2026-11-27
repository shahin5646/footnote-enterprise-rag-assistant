"""Create least-privilege read-only footnote_api Postgres role for API runtime (Part B B2).

Revision ID: 004_api_read_role
Revises: 003_add_parser_commit
Create Date: 2026-11-25 02:05:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "004_api_read_role"
down_revision: str | None = "003_add_parser_commit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

READ_TABLES = (
    "profiles",
    "companies",
    "analyst_coverage",
    "filings",
    "chunks",
    "chunks_technology",
    "chunks_consumer_cyclical",
    "chunks_communication_services",
    "chunks_default",
)


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'footnote_api') THEN
                CREATE ROLE footnote_api NOLOGIN;
            END IF;
        END
        $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA public TO footnote_api;")
    tables_csv = ", ".join(READ_TABLES)
    op.execute(f"GRANT SELECT ON TABLE {tables_csv} TO footnote_api;")
    op.execute(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE {tables_csv} FROM footnote_api;")


def downgrade() -> None:
    tables_csv = ", ".join(READ_TABLES)
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'footnote_api') THEN
                REVOKE ALL PRIVILEGES ON TABLE {tables_csv} FROM footnote_api;
                REVOKE USAGE ON SCHEMA public FROM footnote_api;
            END IF;
        END
        $$;
        """
    )
