"""Add ingestion_jobs, answer_cache, and filing supersession/withdrawal columns (M5).

Revision ID: 006_m5_ingestion_jobs_and_cache
Revises: 005_m4_audit_threads_feedback
Create Date: 2026-11-25 04:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "006_m5_ingestion_jobs_and_cache"
down_revision: str | None = "005_m4_audit_threads_feedback"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "filings",
        sa.Column("superseded_by_accession", sa.String(length=30), nullable=True),
    )
    op.add_column(
        "filings",
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "ingestion_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("accession", sa.String(length=30), nullable=False),
        sa.Column("company_ticker", sa.String(length=10), nullable=True),
        sa.Column("form", sa.String(length=10), nullable=True),
        sa.Column("fiscal_year", sa.Integer(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("filing_date", sa.Date(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column(
            "run_after",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("locked_by", sa.String(length=64), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("rows_written", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("embedding_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'dead')",
            name="check_ingestion_job_status",
        ),
    )
    op.create_index("ix_ingestion_jobs_accession", "ingestion_jobs", ["accession"])
    op.create_index("ix_ingestion_jobs_company_ticker", "ingestion_jobs", ["company_ticker"])
    op.create_index("ix_ingestion_jobs_status_run_after", "ingestion_jobs", ["status", "run_after"])

    op.create_table(
        "answer_cache",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("cache_key", sa.String(length=128), nullable=False, unique=True),
        sa.Column("coverage_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "resolved_companies",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "resolved_fiscal_years",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("question_embedding", Vector(1536), nullable=True),
        sa.Column("answer_text", sa.Text(), nullable=False),
        sa.Column(
            "citations",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("index_version", sa.String(length=40), nullable=False),
        sa.Column("prompt_version", sa.String(length=20), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_valid", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_answer_cache_coverage_hash", "answer_cache", ["coverage_hash"])
    op.create_index(
        "ix_answer_cache_valid_coverage", "answer_cache", ["is_valid", "coverage_hash"]
    )
    op.create_index(
        "ix_answer_cache_embedding_hnsw",
        "answer_cache",
        ["question_embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"question_embedding": "vector_cosine_ops"},
    )

    for tbl in ("ingestion_jobs", "answer_cache"):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")

    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE answer_cache TO footnote_api;"
    )


def downgrade() -> None:
    op.drop_index("ix_answer_cache_embedding_hnsw", table_name="answer_cache")
    op.drop_index("ix_answer_cache_valid_coverage", table_name="answer_cache")
    op.drop_index("ix_answer_cache_coverage_hash", table_name="answer_cache")
    op.drop_table("answer_cache")
    op.drop_index("ix_ingestion_jobs_status_run_after", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_company_ticker", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_accession", table_name="ingestion_jobs")
    op.drop_table("ingestion_jobs")
    op.drop_column("filings", "withdrawn_at")
    op.drop_column("filings", "superseded_by_accession")
