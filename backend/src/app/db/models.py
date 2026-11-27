import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy import (
    text as sa_text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy declarative models."""


# External table stub for Supabase Auth's auth.users table
# Allows SQLAlchemy DeclarativeBase to resolve foreign keys to auth.users.id
Table(
    "users",
    Base.metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    schema="auth",
)


class Profile(Base):
    """User profile referencing auth.users from Supabase Auth."""

    __tablename__ = "profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auth.users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="analyst")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


    coverages: Mapped[list["AnalystCoverage"]] = relationship(
        "AnalystCoverage", back_populates="profile", cascade="all, delete-orphan"
    )


class Company(Base):
    """Tracked public companies."""

    __tablename__ = "companies"

    ticker: Mapped[str] = mapped_column(String(10), primary_key=True)
    cik: Mapped[str] = mapped_column(String(10), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    sector: Mapped[str] = mapped_column(Text, nullable=False)
    fiscal_year_end_month: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


    __table_args__ = (
        UniqueConstraint("cik", name="uq_companies_cik"),
        UniqueConstraint("ticker", "sector", name="uq_companies_ticker_sector"),
        Index("ix_companies_cik", "cik"),
        Index("ix_companies_sector", "sector"),
    )

    filings: Mapped[list["Filing"]] = relationship("Filing", back_populates="company")


class AnalystCoverage(Base):
    """Which companies each analyst may see."""

    __tablename__ = "analyst_coverage"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    company_ticker: Mapped[str] = mapped_column(
        String(10),
        ForeignKey("companies.ticker", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


    __table_args__ = (
        UniqueConstraint("profile_id", "company_ticker", name="uq_analyst_coverage"),
    )

    profile: Mapped["Profile"] = relationship("Profile", back_populates="coverages")


class Filing(Base):
    """SEC filings metadata."""

    __tablename__ = "filings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    company_ticker: Mapped[str] = mapped_column(
        String(10),
        ForeignKey("companies.ticker", ondelete="RESTRICT"),
        nullable=False,
    )
    form: Mapped[str] = mapped_column(String(10), nullable=False)
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    filing_date: Mapped[date] = mapped_column(Date, nullable=False)
    accession: Mapped[str] = mapped_column(String(30), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="processing")
    superseded_by_accession: Mapped[str | None] = mapped_column(String(30), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    parser_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


    __table_args__ = (
        UniqueConstraint("accession", name="uq_filings_accession"),
        Index("ix_filings_ticker_fy_status", "company_ticker", "fiscal_year", "status"),
    )

    company: Mapped["Company"] = relationship("Company", back_populates="filings")
    chunks: Mapped[list["Chunk"]] = relationship("Chunk", back_populates="filing")


class Chunk(Base):
    """Text and table passages partitioned by sector."""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sector: Mapped[str] = mapped_column(Text, primary_key=True)
    filing_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("filings.id", ondelete="CASCADE"),
        nullable=False,
    )
    company_ticker: Mapped[str] = mapped_column(String(10), nullable=False)
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    printed_page: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, default="text")
    table_group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    table_part: Mapped[int | None] = mapped_column(Integer, nullable=True)
    header: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(1536), nullable=True)
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', coalesce(header, '') || ' ' || text)"),
        nullable=True,
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )
    @property
    def accession(self) -> str | None:
        """Extract filing accession from chunk metadata if available."""
        if self.metadata_ and isinstance(self.metadata_, dict):
            return self.metadata_.get("accession")
        return None

    __table_args__ = (
        ForeignKeyConstraint(
            ["company_ticker", "sector"],
            ["companies.ticker", "companies.sector"],
            name="fk_chunks_company_sector",
            ondelete="RESTRICT",
        ),
        CheckConstraint("length(trim(sector)) > 0", name="check_chunk_sector_not_empty"),
        Index("ix_chunks_company_fy_page", "company_ticker", "fiscal_year", "printed_page"),
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv_gin", "tsv", postgresql_using="gin"),
    )

    filing: Mapped["Filing"] = relationship("Filing", back_populates="chunks")

    __allow_unmapped__ = True
    # Transient attributes populated during retrieval scoring
    distance: float | None = None
    similarity_score: float | None = None
    ts_rank: float | None = None
    rrf_score: float | None = None
    relevance_score: float | None = None


class Thread(Base):
    """Analyst conversation thread (retained 90 days per decision Q5)."""

    __tablename__ = "threads"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(Text, nullable=False, default="New conversation")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )

    messages: Mapped[list["Message"]] = relationship(
        "Message", back_populates="thread", cascade="all, delete-orphan"
    )


class Message(Base):
    """Persisted turn in a chat thread (last 20 turns loaded per request per Q5)."""

    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    thread_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("threads.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    notice: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    done_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


    thread: Mapped["Thread"] = relationship("Thread", back_populates="messages")


class Feedback(Base):
    """Thumbs up (+1) / down (-1) feedback attached to an assistant message."""

    __tablename__ = "feedback"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rating: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


    __table_args__ = (
        CheckConstraint("rating IN (-1, 1)", name="check_feedback_rating"),
    )


class AuditLog(Base):
    """Append-only security and coverage audit ledger (architecture §8b)."""

    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )


class IngestionJob(Base):
    """Durable background queue row claimed via FOR UPDATE SKIP LOCKED (M5; architecture §10)."""

    __tablename__ = "ingestion_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    accession: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    company_ticker: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    form: Mapped[str | None] = mapped_column(String(10), nullable=True)
    fiscal_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    filing_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )
    locked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    rows_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )

    __table_args__ = (
        Index("ix_ingestion_jobs_status_run_after", "status", "run_after"),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'dead')",
            name="check_ingestion_job_status",
        ),
    )


class AnswerCache(Base):
    """Exact and semantic answer cache scoped by coverage hash and versions (M5/M7; architecture §10)."""

    __tablename__ = "answer_cache"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa_text("gen_random_uuid()"),
    )
    cache_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    coverage_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resolved_companies: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    resolved_fiscal_years: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    resolved_filing_types: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    question_embedding: Mapped[Any] = mapped_column(Vector(1536), nullable=True)
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    index_version: Mapped[str] = mapped_column(String(40), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(20), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=sa_text("now()"),
    )

    __table_args__ = (
        Index("ix_answer_cache_valid_coverage", "is_valid", "coverage_hash"),
        Index(
            "ix_answer_cache_scope_lookup",
            "is_valid",
            "coverage_hash",
            "index_version",
            "prompt_version",
            "model_version",
            "created_at",
        ),
        Index(
            "ix_answer_cache_embedding_hnsw",
            "question_embedding",
            postgresql_using="hnsw",
            postgresql_ops={"question_embedding": "vector_cosine_ops"},
        ),
    )

