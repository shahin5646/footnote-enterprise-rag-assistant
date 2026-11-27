"""Filing ingestion pipeline.

Orchestrates parsing, chunking, embedding, and atomic database persistence for SEC filings.
"""

from __future__ import annotations

import hashlib
import subprocess
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chunk, Company, Filing
from app.ingestion.chunker import create_chunks_from_pages
from app.ingestion.embed import EmbeddingClient
from app.ingestion.parser import parse_10k_html

INGESTION_ENGINE_FILES = [
    "parser.py",
    "chunker.py",
    "pipeline.py",
    "embed.py",
]


def compute_ingestion_engine_hash(ingestion_dir: Path | None = None) -> str:
    """Compute normalized composite SHA-256 of the 4 ingestion engine source files.

    Files:
    - parser.py
    - chunker.py
    - pipeline.py
    - embed.py

    Normalizes CRLF to LF so hashes are bit-identical across Windows and Linux checkouts.
    Invariant across git commits to documentation, tests, or scripts.
    """
    base_dir = ingestion_dir or Path(__file__).resolve().parent
    h = hashlib.sha256()
    for fname in INGESTION_ENGINE_FILES:
        fpath = base_dir / fname
        if fpath.exists():
            content = fpath.read_bytes().replace(b"\r\n", b"\n")
            h.update(hashlib.sha256(content).digest())
    return h.hexdigest()[:16]


def get_current_git_commit() -> str:
    """Retrieve the current HEAD git commit hash."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "unknown"


def is_git_dirty() -> bool:
    """Check whether the git working tree has uncommitted changes."""
    try:
        res = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=True,
        )
        return bool(res.stdout.strip())
    except (subprocess.SubprocessError, OSError):
        return False


@dataclass(frozen=True)
class FilingMetadata:
    """Canonical filing metadata for ingestion."""

    key: str
    ticker: str
    cik: str
    company_name: str
    sector: str
    fiscal_year: int
    period_end: date
    filing_date: date
    accession: str
    source_url: str
    relative_path: str
    fiscal_year_end_month: int = 12
    form: str = "10-K"


KNOWN_FILINGS: dict[str, FilingMetadata] = {
    "0000320193-25-000079": FilingMetadata(
        key="aapl_fy2025",
        ticker="AAPL",
        cik="0000320193",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm",
        relative_path="data/downloads/2025/aapl_10-k_2025-10-31_0000320193-25-000079.htm",
        fiscal_year_end_month=9,
    ),
    "0000320193-21-000105": FilingMetadata(
        key="aapl_fy2021",
        ticker="AAPL",
        cik="0000320193",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2021,
        period_end=date(2021, 9, 25),
        filing_date=date(2021, 10, 29),
        accession="0000320193-21-000105",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019321000105/aapl-20210925.htm",
        relative_path="data/downloads/2021/aapl_10-k_2021-10-29_0000320193-21-000105.htm",
        fiscal_year_end_month=9,
    ),
    "0000320193-23-000106": FilingMetadata(
        key="aapl_fy2023",
        ticker="AAPL",
        cik="0000320193",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2023,
        period_end=date(2023, 9, 30),
        filing_date=date(2023, 11, 30),
        accession="0000320193-23-000106",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019323000106/aapl-20230930.htm",
        relative_path="data/downloads/2023/aapl_10-k_2023-11-03_0000320193-23-000106.htm",
        fiscal_year_end_month=9,
    ),
    "0001018724-25-000004": FilingMetadata(
        key="amzn_fy2024",
        ticker="AMZN",
        cik="0001018724",
        company_name="Amazon.com, Inc.",
        sector="Consumer Cyclical",
        fiscal_year=2024,
        period_end=date(2024, 12, 31),
        filing_date=date(2025, 2, 7),
        accession="0001018724-25-000004",
        source_url="https://www.sec.gov/Archives/edgar/data/1018724/000101872425000004/amzn-20241231.htm",
        relative_path="data/downloads/2024/amzn_10-k_2025-02-07_0001018724-25-000004.htm",
        fiscal_year_end_month=12,
    ),
    "0001652044-24-000022": FilingMetadata(
        key="googl_fy2023",
        ticker="GOOGL",
        cik="0001652044",
        company_name="Alphabet Inc.",
        sector="Communication Services",
        fiscal_year=2023,
        period_end=date(2023, 12, 31),
        filing_date=date(2024, 1, 31),
        accession="0001652044-24-000022",
        source_url="https://www.sec.gov/Archives/edgar/data/1652044/000165204424000022/goog-20231231.htm",
        relative_path="data/downloads/2023/googl_10-k_2024-01-31_0001652044-24-000022.htm",
        fiscal_year_end_month=12,
    ),
    "0001652044-25-000014": FilingMetadata(
        key="googl_fy2024",
        ticker="GOOGL",
        cik="0001652044",
        company_name="Alphabet Inc.",
        sector="Communication Services",
        fiscal_year=2024,
        period_end=date(2024, 12, 31),
        filing_date=date(2025, 2, 5),
        accession="0001652044-25-000014",
        source_url="https://www.sec.gov/Archives/edgar/data/1652044/000165204425000014/goog-20241231.htm",
        relative_path="data/downloads/2024/googl_10-k_2025-02-05_0001652044-25-000014.htm",
        fiscal_year_end_month=12,
    ),
    "0000950170-25-100235": FilingMetadata(
        key="msft_fy2025",
        ticker="MSFT",
        cik="0000789019",
        company_name="Microsoft Corporation",
        sector="Technology",
        fiscal_year=2025,
        period_end=date(2025, 6, 30),
        filing_date=date(2025, 7, 30),
        accession="0000950170-25-100235",
        source_url="https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm",
        relative_path="data/downloads/2025/msft_10-k_2025-07-30_0000950170-25-100235.htm",
        fiscal_year_end_month=6,
    ),
    "0001045810-24-000029": FilingMetadata(
        key="nvda_fy2024",
        ticker="NVDA",
        cik="0001045810",
        company_name="NVIDIA Corporation",
        sector="Technology",
        fiscal_year=2024,
        period_end=date(2024, 1, 28),
        filing_date=date(2024, 2, 21),
        accession="0001045810-24-000029",
        source_url="https://www.sec.gov/Archives/edgar/data/1045810/000104581024000029/nvda-20240128.htm",
        relative_path="data/downloads/2024/nvda_10-k_2024-02-21_0001045810-24-000029.htm",
        fiscal_year_end_month=1,
    ),
    "0001045810-25-000023": FilingMetadata(
        key="nvda_fy2025",
        ticker="NVDA",
        cik="0001045810",
        company_name="NVIDIA Corporation",
        sector="Technology",
        fiscal_year=2025,
        period_end=date(2025, 1, 26),
        filing_date=date(2025, 2, 26),
        accession="0001045810-25-000023",
        source_url="https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm",
        relative_path="data/downloads/2025/nvda_10-k_2025-02-26_0001045810-25-000023.htm",
        fiscal_year_end_month=1,
    ),
}

# Alias by filing key as well
KEY_TO_METADATA: dict[str, FilingMetadata] = {m.key: m for m in KNOWN_FILINGS.values()}


@dataclass
class IngestionReport:
    """Execution report and statistics for a single ingested filing."""

    filing_id: uuid.UUID
    accession: str
    company_ticker: str
    fiscal_year: int
    page_count: int
    chunk_count: int
    embedding_count: int
    total_tokens_used: int
    estimated_cost_usd: float
    status: str
    parser_commit: str


async def ingest_filing(
    session: AsyncSession,
    html_path: Path,
    ticker: str,
    cik: str,
    company_name: str,
    sector: str,
    fiscal_year: int,
    period_end: date,
    filing_date: date,
    accession: str,
    source_url: str,
    fiscal_year_end_month: int = 12,
    form: str = "10-K",
    parser_commit: str | None = None,
    allow_dirty: bool = False,
    force: bool = False,
) -> IngestionReport:
    """Ingest an SEC filing end-to-end.

    Idempotent by construction: re-running with the same content generates identical
    deterministic chunk IDs, replaces existing chunks, and leaves zero duplicate rows.
    """
    if not allow_dirty and is_git_dirty():
        raise RuntimeError("Cannot ingest from an uncommitted/dirty git tree (Rule: Never ingest from an uncommitted tree)")

    commit_hash = parser_commit or compute_ingestion_engine_hash()

    raw_bytes = html_path.read_bytes()
    raw_html = raw_bytes.decode("utf-8", errors="ignore")
    content_hash = hashlib.sha256(raw_bytes).hexdigest()

    # 1. Check existing Filing record for content-hash skip
    stmt_filing = select(Filing).where(Filing.accession == accession)
    f_res = await session.execute(stmt_filing)
    filing = f_res.scalar_one_or_none()

    embedder = EmbeddingClient()

    # Content-hash skip: skip only if status is ready AND content_hash matches
    # AND parser_commit matches AND embedding model/version matches (otherwise re-ingest)
    if (
        filing is not None
        and filing.status == "ready"
        and filing.content_hash == content_hash
        and filing.parser_commit == commit_hash
        and not force
    ):
        stmt_chunk = select(Chunk).where(Chunk.filing_id == filing.id).limit(1)
        chunk_res = await session.execute(stmt_chunk)
        sample_chunk = chunk_res.scalar_one_or_none()
        if (
            sample_chunk is not None
            and sample_chunk.metadata_.get("embedding_model") == embedder.model
            and sample_chunk.metadata_.get("chunker_version", "v1") == "v1"
        ):
            stmt_count = select(func.count(Chunk.id)).where(Chunk.filing_id == filing.id)
            count_res = await session.execute(stmt_count)
            existing_chunk_count = count_res.scalar_one()
            return IngestionReport(
                filing_id=filing.id,
                accession=accession,
                company_ticker=ticker,
                fiscal_year=fiscal_year,
                page_count=filing.page_count,
                chunk_count=existing_chunk_count,
                embedding_count=0,
                total_tokens_used=0,
                estimated_cost_usd=0.0,
                status="ready",
                parser_commit=filing.parser_commit or commit_hash,
            )

    # 2. Parse HTML into pages in memory (DB is NOT touched yet)
    pages = parse_10k_html(raw_html)

    # Temporary filing_id for chunk generation (will be synced with actual filing.id)
    temp_filing_id = filing.id if filing else uuid.uuid4()

    # 3. Create deterministic chunks in memory
    chunks_records = create_chunks_from_pages(
        pages=pages,
        filing_id=temp_filing_id,
        company_ticker=ticker,
        company_name=company_name,
        sector=sector,
        fiscal_year=fiscal_year,
        period_end_str=period_end.strftime("%b %d, %Y"),
        filing_date_str=filing_date.isoformat(),
        accession=accession,
        content_hash=content_hash,
        source_url=source_url,
        form=form,
    )

    # Annotate chunk metadata with parser_commit and embedding_model
    for c in chunks_records:
        c.metadata["parser_commit"] = commit_hash
        c.metadata["embedding_model"] = embedder.model

    # 4. Embed chunks in memory (prior to touching existing database chunks)
    chunk_texts = [f"{c.header}\n\n{c.text}" for c in chunks_records]
    embeddings = await embedder.embed_chunks(chunk_texts, is_public_data=True, batch_size=25)

    # 5. Atomic database transaction:
    # Ensure Company exists
    stmt_comp = select(Company).where(Company.ticker == ticker)
    comp_res = await session.execute(stmt_comp)
    comp = comp_res.scalar_one_or_none()
    if not comp:
        comp = Company(
            ticker=ticker,
            cik=cik,
            name=company_name,
            sector=sector,
            fiscal_year_end_month=fiscal_year_end_month,
        )
        session.add(comp)
        await session.flush()

    # Ensure Filing exists
    if filing:
        filing_id = filing.id
        filing.status = "ready"
        filing.content_hash = content_hash
        filing.page_count = len(pages)
        filing.parser_commit = commit_hash
    else:
        filing = Filing(
            company_ticker=ticker,
            form=form,
            fiscal_year=fiscal_year,
            period_end=period_end,
            filing_date=filing_date,
            accession=accession,
            content_hash=content_hash,
            page_count=len(pages),
            status="ready",
            parser_commit=commit_hash,
        )
        session.add(filing)
        await session.flush()
        filing_id = filing.id

    # Sync filing_id on chunk records
    for c in chunks_records:
        c.filing_id = filing_id

    # Delete old chunks and add new chunks atomically
    await session.execute(delete(Chunk).where(Chunk.filing_id == filing_id))
    db_chunks = [
        Chunk(
            id=c.id,
            sector=c.sector,
            filing_id=filing_id,
            company_ticker=c.company_ticker,
            fiscal_year=c.fiscal_year,
            printed_page=c.printed_page,
            section=c.section,
            kind=c.kind,
            table_group=c.table_group,
            table_part=c.table_part,
            header=c.header,
            text=c.text,
            embedding=emb,
            metadata_=c.metadata,
        )
        for c, emb in zip(chunks_records, embeddings, strict=True)
    ]
    session.add_all(db_chunks)
    await session.commit()

    return IngestionReport(
        filing_id=filing_id,
        accession=accession,
        company_ticker=ticker,
        fiscal_year=fiscal_year,
        page_count=len(pages),
        chunk_count=len(db_chunks),
        embedding_count=len(embeddings),
        total_tokens_used=embedder.total_tokens_used,
        estimated_cost_usd=embedder.estimated_cost_usd,
        status="ready",
        parser_commit=commit_hash,
    )


async def ingest_known_filing(
    session: AsyncSession,
    identifier: str,
    allow_dirty: bool = False,
    force: bool = False,
) -> IngestionReport:
    """Ingest a filing specified by accession or filing key."""
    meta = KNOWN_FILINGS.get(identifier) or KEY_TO_METADATA.get(identifier)
    if not meta:
        raise ValueError(f"Unknown filing identifier: {identifier}")

    html_path = Path(meta.relative_path)
    if not html_path.exists():
        # Fallback if running from within backend/
        html_path = Path("..") / meta.relative_path
    if not html_path.exists():
        raise FileNotFoundError(f"HTML file not found for {identifier}: {meta.relative_path}")

    return await ingest_filing(
        session=session,
        html_path=html_path,
        ticker=meta.ticker,
        cik=meta.cik,
        company_name=meta.company_name,
        sector=meta.sector,
        fiscal_year=meta.fiscal_year,
        period_end=meta.period_end,
        filing_date=meta.filing_date,
        accession=meta.accession,
        source_url=meta.source_url,
        fiscal_year_end_month=meta.fiscal_year_end_month,
        form=meta.form,
        allow_dirty=allow_dirty,
        force=force,
    )


async def ingest_apple_fy2025(
    session: AsyncSession,
    html_path: Path | None = None,
    allow_dirty: bool = False,
) -> IngestionReport:
    """Ingest Apple FY2025 10-K filing end-to-end."""
    return await ingest_known_filing(session, "0000320193-25-000079", allow_dirty=allow_dirty)


async def ingest_nvda_fy2025(
    session: AsyncSession,
    html_path: Path | None = None,
    allow_dirty: bool = False,
) -> IngestionReport:
    """Ingest NVIDIA FY2025 10-K filing end-to-end."""
    return await ingest_known_filing(session, "0001045810-25-000023", allow_dirty=allow_dirty)
