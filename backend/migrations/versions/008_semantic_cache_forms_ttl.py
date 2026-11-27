"""Add resolved_filing_types, composite scope/TTL lookup index, and API SELECT RLS policy on answer_cache.

Revision ID: 008_semantic_cache_forms_ttl
Revises: 007_read_login_role
Create Date: 2026-11-27 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "008_semantic_cache_forms_ttl"
down_revision: str | None = "007_read_login_role"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add resolved_filing_types column, scoped TTL index, and SELECT policy for footnote_api."""
    op.add_column(
        "answer_cache",
        sa.Column(
            "resolved_filing_types",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.create_index(
        "ix_answer_cache_scope_lookup",
        "answer_cache",
        [
            "is_valid",
            "coverage_hash",
            "index_version",
            "prompt_version",
            "model_version",
            "created_at",
        ],
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'footnote_api')
               AND NOT EXISTS (
                   SELECT 1 FROM pg_policies
                   WHERE schemaname = 'public'
                     AND tablename = 'answer_cache'
                     AND policyname = 'answer_cache_api_select'
               ) THEN
                CREATE POLICY answer_cache_api_select
                    ON answer_cache
                    FOR SELECT
                    TO footnote_api
                    USING (true);
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    """Drop API SELECT policy, scoped TTL index, and resolved_filing_types column."""
    op.execute("DROP POLICY IF EXISTS answer_cache_api_select ON answer_cache;")
    op.drop_index("ix_answer_cache_scope_lookup", table_name="answer_cache")
    op.drop_column("answer_cache", "resolved_filing_types")
