"""Initial schema: profiles, companies, analyst_coverage, filings, partitioned chunks

Revision ID: 001_initial_schema
Revises: None
Create Date: 2026-11-22 12:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Enable pgvector extension
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")

    # 2. Table: profiles (references auth.users)
    op.create_table(
        "profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("role", sa.String(length=20), nullable=False, server_default="analyst"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["id"], ["auth.users.id"], ondelete="CASCADE"),
    )

    # 3. Table: companies
    op.create_table(
        "companies",
        sa.Column("ticker", sa.String(length=10), primary_key=True),
        sa.Column("cik", sa.String(length=10), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sector", sa.Text(), nullable=False),
        sa.Column("fiscal_year_end_month", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("cik", name="uq_companies_cik"),
        sa.UniqueConstraint("ticker", "sector", name="uq_companies_ticker_sector"),
    )
    op.create_index("ix_companies_cik", "companies", ["cik"])
    op.create_index("ix_companies_sector", "companies", ["sector"])

    # 4. Table: analyst_coverage
    op.create_table(
        "analyst_coverage",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("company_ticker", sa.String(length=10), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["company_ticker"], ["companies.ticker"], ondelete="CASCADE"),
        sa.UniqueConstraint("profile_id", "company_ticker", name="uq_analyst_coverage"),
    )
    op.create_index("ix_analyst_coverage_profile_id", "analyst_coverage", ["profile_id"])
    op.create_index("ix_analyst_coverage_company_ticker", "analyst_coverage", ["company_ticker"])

    # 5. Table: filings
    op.create_table(
        "filings",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("company_ticker", sa.String(length=10), nullable=False),
        sa.Column("form", sa.String(length=10), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("filing_date", sa.Date(), nullable=False),
        sa.Column("accession", sa.String(length=30), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="processing"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["company_ticker"], ["companies.ticker"], ondelete="RESTRICT"),
        sa.UniqueConstraint("accession", name="uq_filings_accession"),
    )
    op.create_index(
        "ix_filings_ticker_fy_status",
        "filings",
        ["company_ticker", "fiscal_year", "status"],
    )

    # 6. Table: chunks (Partitioned by LIST (sector))
    op.execute(
        """
        CREATE TABLE chunks (
            id VARCHAR(64) NOT NULL,
            sector TEXT NOT NULL,
            filing_id UUID NOT NULL REFERENCES filings(id) ON DELETE CASCADE,
            company_ticker VARCHAR(10) NOT NULL,
            fiscal_year INTEGER NOT NULL,
            printed_page INTEGER NOT NULL,
            section TEXT NOT NULL,
            kind VARCHAR(20) NOT NULL DEFAULT 'text',
            table_group VARCHAR(64),
            table_part INTEGER,
            header TEXT NOT NULL,
            text TEXT NOT NULL,
            embedding vector(1536),
            tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(header, '') || ' ' || text)) STORED,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_chunks PRIMARY KEY (id, sector),
            CONSTRAINT fk_chunks_company_sector FOREIGN KEY (company_ticker, sector) REFERENCES companies(ticker, sector) ON DELETE RESTRICT,
            CONSTRAINT check_chunk_sector_not_empty CHECK (length(trim(sector)) > 0)
        ) PARTITION BY LIST (sector);
        """
    )

    # 7. Initial sector partitions derived from real company list (Condition 5)
    # - Technology: Apple, Microsoft, NVIDIA
    # - Consumer Cyclical: Amazon
    # - Communication Services: Alphabet
    # - Default: Catch-all for newly added sectors during corpus growth
    op.execute("CREATE TABLE chunks_technology PARTITION OF chunks FOR VALUES IN ('Technology');")
    op.execute("CREATE TABLE chunks_consumer_cyclical PARTITION OF chunks FOR VALUES IN ('Consumer Cyclical');")
    op.execute("CREATE TABLE chunks_communication_services PARTITION OF chunks FOR VALUES IN ('Communication Services');")
    op.execute("CREATE TABLE chunks_default PARTITION OF chunks DEFAULT;")

    # 8. Indexes on chunks
    op.execute("CREATE INDEX ix_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);")
    op.execute("CREATE INDEX ix_chunks_tsv_gin ON chunks USING gin (tsv);")
    op.execute("CREATE INDEX ix_chunks_company_fy_page ON chunks (company_ticker, fiscal_year, printed_page);")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS chunks CASCADE;")
    op.drop_table("filings")
    op.drop_table("analyst_coverage")
    op.drop_table("companies")
    op.drop_table("profiles")
