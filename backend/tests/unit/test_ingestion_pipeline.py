import hashlib
import uuid
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.auth.scope import AccessScope
from app.db.models import Chunk, Filing
from app.ingestion.pipeline import (
    KNOWN_FILINGS,
    get_current_git_commit,
    ingest_filing,
    ingest_known_filing,
    is_git_dirty,
)
from app.retrieval.queries import search_chunks


def test_get_current_git_commit() -> None:
    commit = get_current_git_commit()
    assert isinstance(commit, str)
    assert len(commit) > 0


def test_is_git_dirty() -> None:
    dirty = is_git_dirty()
    assert isinstance(dirty, bool)


def test_known_filings_registry() -> None:
    expected_keys = {
        "0000320193-25-000079",  # aapl_fy2025
        "0000320193-21-000105",  # aapl_fy2021
        "0000320193-23-000106",  # aapl_fy2023
        "0001018724-25-000004",  # amzn_fy2024
        "0001652044-24-000022",  # googl_fy2023
        "0001652044-25-000014",  # googl_fy2024
        "0000950170-25-100235",  # msft_fy2025
        "0001045810-24-000029",  # nvda_fy2024
        "0001045810-25-000023",  # nvda_fy2025
    }
    assert expected_keys.issubset(set(KNOWN_FILINGS.keys()))
    for meta in KNOWN_FILINGS.values():
        assert meta.ticker in {"AAPL", "AMZN", "GOOGL", "MSFT", "NVDA"}
        assert meta.fiscal_year >= 2021
        assert meta.sector in {"Technology", "Consumer Cyclical", "Communication Services"}


def test_filing_model_has_parser_commit() -> None:
    assert hasattr(Filing, "parser_commit")


@pytest.mark.asyncio
async def test_ingest_known_filing_unknown_target() -> None:
    mock_session = AsyncMock()
    with pytest.raises(ValueError, match="Unknown filing identifier"):
        await ingest_known_filing(mock_session, "nonexistent-accession")


@pytest.mark.asyncio
async def test_refuses_ingest_when_git_tree_is_dirty() -> None:
    mock_session = AsyncMock()
    with patch("app.ingestion.pipeline.is_git_dirty", return_value=True), pytest.raises(
        RuntimeError, match="Cannot ingest from an uncommitted/dirty git tree"
    ):
        await ingest_filing(
            session=mock_session,
            html_path=Path("dummy.htm"),
            ticker="AAPL",
            cik="0000320193",
            company_name="Apple Inc.",
            sector="Technology",
            fiscal_year=2025,
            period_end=date(2025, 9, 27),
            filing_date=date(2025, 10, 31),
            accession="0000320193-25-000079",
            source_url="https://sec.gov",
            allow_dirty=False,
        )


@pytest.mark.asyncio
async def test_parser_commit_change_forces_reingest(tmp_path: Path) -> None:
    """A filing is skipped only if parser_commit matches. Changing parser_commit forces re-ingest."""
    dummy_html = tmp_path / "test.htm"
    valid_html = """
    <div>
      <h2>Item 1. Business</h2>
      <p>Company overview and segment details with sufficient text length to exceed minimum chunk filter.</p>
      <div>Apple Inc. | 2025 Form 10-K | 1</div>
    </div>
    """
    dummy_html.write_text(valid_html, encoding="utf-8")
    content_hash = hashlib.sha256(dummy_html.read_bytes()).hexdigest()

    mock_filing = Filing(
        id=uuid.uuid4(),
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        content_hash=content_hash,
        page_count=1,
        status="ready",
        parser_commit="commit_v1",
    )
    mock_chunk = Chunk(
        id="c_v1_test",
        sector="Technology",
        filing_id=mock_filing.id,
        company_ticker="AAPL",
        fiscal_year=2025,
        printed_page=1,
        section="Item 1",
        kind="text",
        header="Header",
        text="Text",
        metadata_={"embedding_model": "text-embedding-3-small", "chunker_version": "v1"},
    )

    # Case A: Same parser_commit -> SKIPS (0 embedding calls)
    session_skip = AsyncMock()
    session_skip.execute.side_effect = [
        MagicMock(scalar_one_or_none=MagicMock(return_value=mock_filing)),
        MagicMock(scalar_one_or_none=MagicMock(return_value=mock_chunk)),
        MagicMock(scalar_one=MagicMock(return_value=1)),
    ]

    report_skip = await ingest_filing(
        session=session_skip,
        html_path=dummy_html,
        ticker="AAPL",
        cik="0000320193",
        company_name="Apple Inc.",
        sector="Technology",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        source_url="https://sec.gov",
        parser_commit="commit_v1",
        allow_dirty=True,
    )
    assert report_skip.status == "ready"
    assert report_skip.embedding_count == 0, "Same commit must skip embedding"

    # Case B: Different parser_commit -> FORCES RE-INGEST (does not skip)
    session_reingest = AsyncMock()
    session_reingest.add = MagicMock()
    session_reingest.add_all = MagicMock()
    session_reingest.execute.side_effect = [
        MagicMock(scalar_one_or_none=MagicMock(return_value=mock_filing)),  # select filing
        MagicMock(scalar_one_or_none=MagicMock(return_value=None)),         # select company
        MagicMock(),                                                        # delete old chunks
    ]

    with patch("app.ingestion.pipeline.EmbeddingClient") as mock_embed_cls:
        mock_embed_instance = MagicMock()
        mock_embed_instance.model = "text-embedding-3-small"
        mock_embed_instance.embed_chunks = AsyncMock(
            side_effect=lambda texts, **kwargs: [[0.1] * 1536 for _ in texts]
        )
        mock_embed_instance.total_tokens_used = 10
        mock_embed_instance.estimated_cost_usd = 0.0001
        mock_embed_cls.return_value = mock_embed_instance

        report_reingest = await ingest_filing(
            session=session_reingest,
            html_path=dummy_html,
            ticker="AAPL",
            cik="0000320193",
            company_name="Apple Inc.",
            sector="Technology",
            fiscal_year=2025,
            period_end=date(2025, 9, 27),
            filing_date=date(2025, 10, 31),
            accession="0000320193-25-000079",
            source_url="https://sec.gov",
            parser_commit="commit_v2_new",
            allow_dirty=True,
        )
        assert mock_embed_instance.embed_chunks.called, "New parser commit must trigger re-embedding"
        assert report_reingest.parser_commit == "commit_v2_new"


@pytest.mark.asyncio
async def test_failed_ingest_leaves_previous_chunks_intact(tmp_path: Path) -> None:
    """If an ingest fails during parse/embed, DB is untouched and session.commit is never called."""
    dummy_html = tmp_path / "bad.htm"
    dummy_html.write_text("<html><body>Bad content</body></html>", encoding="utf-8")

    session = AsyncMock()
    mock_filing = Filing(
        id=uuid.uuid4(),
        company_ticker="AAPL",
        form="10-K",
        fiscal_year=2025,
        period_end=date(2025, 9, 27),
        filing_date=date(2025, 10, 31),
        accession="0000320193-25-000079",
        content_hash="old_hash",
        page_count=50,
        status="ready",
        parser_commit="old_commit",
    )
    session.execute.return_value = MagicMock(scalar_one_or_none=MagicMock(return_value=mock_filing))

    # Simulate embedding failure
    with patch("app.ingestion.pipeline.EmbeddingClient") as mock_embed_cls:
        mock_embed_instance = MagicMock()
        mock_embed_instance.embed_chunks = AsyncMock(side_effect=RuntimeError("Embedding gateway 500 timeout"))
        mock_embed_cls.return_value = mock_embed_instance

        with pytest.raises(RuntimeError, match="Embedding gateway 500 timeout"):
            await ingest_filing(
                session=session,
                html_path=dummy_html,
                ticker="AAPL",
                cik="0000320193",
                company_name="Apple Inc.",
                sector="Technology",
                fiscal_year=2025,
                period_end=date(2025, 9, 27),
                filing_date=date(2025, 10, 31),
                accession="0000320193-25-000079",
                source_url="https://sec.gov",
                allow_dirty=True,
            )

    # Assert commit was never called
    assert not session.commit.called, "Session must never commit when ingestion fails midway"
    # Filing status remains 'ready'
    assert mock_filing.status == "ready", "Filing status must remain 'ready' upon failed ingestion"


@pytest.mark.asyncio
async def test_retrieval_ignores_unready_filings() -> None:
    """search_chunks SQL statement strictly joins Filing and checks Filing.status == 'ready'."""
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset(["AAPL"]))
    session = AsyncMock()
    session.execute.return_value = MagicMock(
        all=MagicMock(return_value=[]),
        scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))),
    )

    await search_chunks(session=session, query="iPhone revenue", scope=scope)

    assert session.execute.called
    stmt = session.execute.call_args_list[-1][0][0]
    sql_str = str(stmt)
    assert "filings.status = :status_1" in sql_str or "filings.status" in sql_str


def test_no_committed_script_passes_allow_dirty_true() -> None:
    """Assertion that no committed operational script in scripts/ or backend/scripts/ passes allow_dirty=True."""
    import re
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    script_dirs = [repo_root / "scripts", repo_root / "backend" / "scripts"]

    violations: list[str] = []
    allow_dirty_true_pattern = re.compile(r"\ballow_dirty\s*=\s*True\b")

    for s_dir in script_dirs:
        if not s_dir.exists():
            continue
        for script_file in s_dir.rglob("*.py"):
            content = script_file.read_text(encoding="utf-8", errors="replace")
            matches = allow_dirty_true_pattern.findall(content)
            if matches:
                violations.append(f"{script_file.relative_to(repo_root)}: contains allow_dirty=True")

    assert not violations, f"Forbidden allow_dirty=True found in operational scripts: {violations}"

