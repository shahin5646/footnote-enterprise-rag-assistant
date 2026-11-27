import uuid
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.auth.scope import AccessScope
from app.core.config import Settings, settings
from app.graph.nodes.cache_equiv import load_cache_equiv_prompt
from app.graph.nodes.claim_check import load_claim_check_prompt
from app.graph.nodes.generate import load_qa_prompt
from app.graph.nodes.subquery_rewrite import load_subquery_rewrite_prompt


@pytest.fixture(autouse=True)
def _clear_prompt_loader_caches():
    """Keep @lru_cache prompt loaders isolated across tests that write temp prompt files."""
    load_qa_prompt.cache_clear()
    load_claim_check_prompt.cache_clear()
    load_cache_equiv_prompt.cache_clear()
    load_subquery_rewrite_prompt.cache_clear()
    yield
    load_qa_prompt.cache_clear()
    load_claim_check_prompt.cache_clear()
    load_cache_equiv_prompt.cache_clear()
    load_subquery_rewrite_prompt.cache_clear()


@pytest.fixture(autouse=True)
def _disable_semantic_cache_by_default(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
):
    """Ignore .env in unit tests and default optional live-LLM/cache flags to False."""
    if request.node.get_closest_marker("integration") is None:
        settings.__dict__.update(Settings(_env_file=None).__dict__)
    monkeypatch.setattr(settings, "SEMANTIC_CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "SEMANTIC_CACHE_EQUIV_ENABLED", False)
    monkeypatch.setattr(settings, "TIER2B_EVIDENCE_CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "SUBQUERY_REWRITE_ENABLED", False)

# Test engine pointing to the throwaway test database
test_url = settings.TEST_DATABASE_URL
if test_url.startswith("postgresql://"):
    test_url = test_url.replace("postgresql://", "postgresql+asyncpg://", 1)
elif test_url.startswith("postgresql+psycopg2://"):
    test_url = test_url.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)

test_engine = create_async_engine(
    test_url,
    echo=False,
    future=True,
    poolclass=NullPool,
)

test_async_session_maker = async_sessionmaker(
    test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


@pytest.fixture
def partner_scope() -> AccessScope:
    """AccessScope for a partner (unrestricted coverage)."""
    return AccessScope(
        user_id=uuid.uuid4(),
        role="partner",
        allowed_tickers=frozenset(),
    )


@pytest.fixture
def apple_analyst_scope() -> AccessScope:
    """AccessScope for an analyst covering only Apple."""
    return AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )


@pytest.fixture
def empty_analyst_scope() -> AccessScope:
    """AccessScope for an analyst with zero covered companies."""
    return AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset(),
    )


@pytest_asyncio.fixture
async def test_db_session() -> AsyncGenerator[AsyncSession]:
    """Provides an isolated database session for integration tests."""
    async with test_async_session_maker() as session:
        try:
            yield session
        finally:
            await session.rollback()
            await session.execute(
                text("TRUNCATE TABLE answer_cache, ingestion_jobs, chunks, filings, analyst_coverage, profiles, companies CASCADE;")
            )
            await session.commit()
            await session.close()
