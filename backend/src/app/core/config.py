import urllib.parse

from pydantic_settings import BaseSettings, SettingsConfigDict

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})


def _is_non_local_url(raw: str) -> bool:
    cleaned = (raw or "").strip()
    if not cleaned:
        return False
    host = (urllib.parse.urlparse(cleaned).hostname or "").strip().lower()
    return bool(host) and host not in _LOCAL_HOSTS


def to_sqlalchemy_url(url: str, driver: str) -> str:
    """Normalize a PostgreSQL URL to use the requested SQLAlchemy driver."""
    for prefix in ("postgresql://", "postgresql+asyncpg://", "postgresql+psycopg2://"):
        if url.startswith(prefix):
            return url.replace(prefix, f"postgresql+{driver}://", 1)
    return url


class Settings(BaseSettings):
    """Application settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Footnote"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: str = "development"
    ALLOWED_ORIGINS: str = "http://localhost:5173"

    # Database URLs
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/postgres"
    READ_DATABASE_URL: str | None = None
    TEST_DATABASE_URL: str = "postgresql://footnote_test:footnote_test_password@localhost:5433/footnote_test"

    # Supabase
    SUPABASE_URL: str = ""
    SUPABASE_ANON_KEY: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""
    SUPABASE_JWT_SECRET: str = ""
    ALLOWED_EMAIL_DOMAINS: str = ""

    # Embedding and LLM Provider
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str | None = None
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    OPENAI_EMBEDDING_DIMENSIONS: int = 1536
    OPENAI_CHAT_MODEL: str = "gpt-5.4-mini-2026-03-17"
    FALLBACK_CHAT_MODEL: str | None = None
    JUDGE_CHAT_MODEL: str | None = None
    REASONING_EFFORT: str = "low"
    MAX_COMPLETION_TOKENS: int = 3000
    GENERATION_TIMEOUT_SECONDS: float = 30.0
    GRAPH_TIMEOUT_SECONDS: float = 60.0

    # Langfuse Tracing
    LANGFUSE_PUBLIC_KEY: str = ""
    LANGFUSE_SECRET_KEY: str = ""
    LANGFUSE_HOST: str = "https://cloud.langfuse.com"

    # Cohere Re-ranker
    COHERE_API_KEY: str = ""
    COHERE_RERANK_MODEL: str = "rerank-v3.5"
    COHERE_API_URL: str = "https://api.cohere.com/v2/rerank"
    COHERE_TIMEOUT_SECONDS: float = 15.0

    # Resilience: Retries, Per-Request Deadline & Circuit Breaker (Architecture §9a; Owner 2026-11-25)
    RETRY_MAX_ATTEMPTS: int = 3
    RETRY_BACKOFF_BASE_SECONDS: float = 0.5
    RETRY_BACKOFF_CAP_SECONDS: float = 8.0
    REQUEST_DEADLINE_SECONDS: float = 9.0
    CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = 5
    CIRCUIT_BREAKER_COOLDOWN_SECONDS: float = 30.0

    # Redis & Ingestion / Canary (M5; Architecture §9, §10, §12)
    REDIS_URL: str = "redis://localhost:6379/0"
    EDGAR_USER_AGENT: str = ""
    INGESTION_MAX_ATTEMPTS: int = 3
    CANARY_DROP_TOLERANCE: float | None = 0.05  # provisional, set from N local runs

    # Rate limits, concurrency, and bulk-extraction caps (M7; Architecture §9)
    RATE_LIMIT_RPM: int = 20  # ASSUMED (confirm): per-user sliding window requests per 60s
    RATE_LIMIT_DAILY_BUDGET: int = 200  # ASSUMED (confirm): per-user requests per 24h
    DAILY_SPEND_CAP_USD: float = 0.05  # global (all users) UTC-day spend cap (cache hits excluded; memory fallback resets on restart)
    GLOBAL_CONCURRENCY_LIMIT: int = 20  # ASSUMED (confirm): max simultaneous LLM/reranker requests
    CONCURRENCY_WAIT_TIMEOUT_SECONDS: float = 2.0
    BULK_EXTRACTION_WINDOW_SECONDS: int = 300
    BULK_EXTRACTION_MAX_REQUESTS: int = 40  # ASSUMED (confirm): distinct targets per window before alert
    MAX_SOURCE_TEXT_CHARS: int = 12000  # endpoint passage result-size cap

    # Exact & semantic cache + kill switch (M7; Architecture §§9, 9a)
    EXACT_CACHE_TTL_SECONDS: int = 3600  # ASSUMED (confirm): 1h TTL for exact Redis entries
    TIER2B_EVIDENCE_CACHE_ENABLED: bool = True
    TIER2B_EVIDENCE_CACHE_TTL_SECONDS: int = 3600  # 1h scoped chunk-id + rerank score cache
    SEMANTIC_CACHE_ENABLED: bool = True
    SEMANTIC_CACHE_THRESHOLD: float = 0.90  # high-confidence direct semantic hit ceiling (>0.8795 near-miss)
    SEMANTIC_CACHE_CANDIDATE_THRESHOLD: float = 0.72  # gray-zone shortlist floor for equiv gate
    SEMANTIC_CACHE_EQUIV_ENABLED: bool = True
    SEMANTIC_CACHE_TTL_SECONDS: int = 86400  # 24h TTL; ingestion invalidates stale entries
    # Bumped idx_v2 -> idx_v3 for corpus-aware filing types and 2-stage gray-zone semantic cache.
    CACHE_INDEX_VERSION: str = "idx_v3"
    CACHE_PROMPT_VERSION: str = "v3"
    SUBQUERY_REWRITE_ENABLED: bool = True
    SUBQUERY_REWRITE_MIN_CHARS: int = 120
    RETRIEVAL_HYBRID_RRF_K: int = 60
    RETRIEVAL_CANDIDATE_LIMIT: int = 20
    RERANK_PER_SUBQUERY_ENABLED: bool = True
    KILL_SWITCH_SAFE_MODE: bool = False  # emergency switch forcing keyword-only safe mode (§9a)
    ONLINE_JUDGE_SAMPLE_RATE: float = 0.0  # 0.0 default in dev/tests; set 0.05 in prod (§11a)

    @property
    def sync_database_url(self) -> str:
        """Synchronous connection string for Alembic migrations via psycopg2."""
        return to_sqlalchemy_url(self.DATABASE_URL, "psycopg2")

    @property
    def async_database_url(self) -> str:
        """Asynchronous connection string for FastAPI application via asyncpg."""
        return to_sqlalchemy_url(self.DATABASE_URL, "asyncpg")

    @property
    def async_read_database_url(self) -> str:
        """Asynchronous connection string for read replica, falling back to primary."""
        return to_sqlalchemy_url(self.READ_DATABASE_URL or self.DATABASE_URL, "asyncpg")


def validate_production_settings(cfg: Settings | None = None) -> None:
    """Fail fast on missing or localhost configuration when ENVIRONMENT=production."""
    target = settings if cfg is None else cfg
    if (target.ENVIRONMENT or "").strip().lower() != "production":
        return

    invalid: list[str] = []
    if not _is_non_local_url(target.DATABASE_URL):
        invalid.append("DATABASE_URL")
    if not _is_non_local_url(target.SUPABASE_URL):
        invalid.append("SUPABASE_URL")
    for key_name in ("SUPABASE_JWT_SECRET", "OPENAI_API_KEY", "COHERE_API_KEY"):
        if not (getattr(target, key_name, "") or "").strip():
            invalid.append(key_name)

    origins = [o.strip() for o in (target.ALLOWED_ORIGINS or "").split(",") if o.strip()]
    if not origins or not all(_is_non_local_url(o) for o in origins):
        invalid.append("ALLOWED_ORIGINS")

    domains = [d.strip() for d in (target.ALLOWED_EMAIL_DOMAINS or "").split(",") if d.strip()]
    if not domains:
        invalid.append("ALLOWED_EMAIL_DOMAINS")

    if invalid:
        raise RuntimeError(
            "Production startup aborted: missing or localhost values for required settings: "
            + ", ".join(invalid)
        )


settings = Settings()
