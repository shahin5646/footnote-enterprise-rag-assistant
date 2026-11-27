from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

import app.api.routes.health as health_module
import app.main as main_module
from app.core.config import settings
from app.main import app, create_app
from app.resilience.redis_client import RedisUnavailableError


@pytest.mark.asyncio
async def test_health_check() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}


@pytest.mark.asyncio
async def test_lifespan_disposes_engines_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    read_dispose = AsyncMock()
    write_dispose = AsyncMock()
    monkeypatch.setattr(main_module, "read_engine", SimpleNamespace(dispose=read_dispose))
    monkeypatch.setattr(main_module, "engine", SimpleNamespace(dispose=write_dispose))

    test_app = create_app()
    async with test_app.router.lifespan_context(test_app):
        assert read_dispose.await_count == 0
        assert write_dispose.await_count == 0

    assert read_dispose.await_count == 1
    assert write_dispose.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "req_header"),
    [
        ("GET", "Authorization"),
        ("POST", "Authorization"),
        ("POST", "Content-Type"),
        ("DELETE", "Authorization"),
    ],
)
async def test_cors_preflight_allows_frontend_methods_and_headers(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    req_header: str,
) -> None:
    origin = "http://localhost:5173"
    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", origin)
    test_app = create_app()

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        preflight = await client.options(
            "/chat/stream",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": req_header,
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == origin
        allowed_methods = preflight.headers.get("access-control-allow-methods", "")
        assert method in allowed_methods

        simple = await client.get("/health", headers={"Origin": origin})
        assert simple.status_code == 200
        exposed = {
            h.strip().lower()
            for h in simple.headers.get("access-control-expose-headers", "").split(",")
            if h.strip()
        }
        assert {"x-thread-id", "retry-after"}.issubset(exposed)


@pytest.mark.asyncio
async def test_cors_preflight_rejects_disallowed_method_and_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin = "http://localhost:5173"
    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", origin)
    test_app = create_app()

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        bad_method = await client.options(
            "/chat/stream",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "PUT",
            },
        )
        assert bad_method.status_code == 400

        bad_header = await client.options(
            "/chat/stream",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "X-Disallowed-Header",
            },
        )
        assert bad_header.status_code == 400


@pytest.mark.asyncio
async def test_health_uses_configured_app_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "APP_VERSION", "9.9.9-test")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "9.9.9-test"}


@pytest.mark.asyncio
async def test_readiness_check_returns_200_when_db_and_redis_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _ok_session():
        yield SimpleNamespace(execute=AsyncMock(return_value=1))

    class _OkRedis:
        def __init__(self, _url: str, *, timeout_seconds: float = 1.0) -> None:
            self.timeout_seconds = timeout_seconds

        async def command(self, *parts: str | float) -> str:
            assert parts == ("PING",)
            return "PONG"

    monkeypatch.setattr(health_module, "async_session_maker", _ok_session)
    monkeypatch.setattr(health_module, "AsyncRedisClient", _OkRedis)
    monkeypatch.setattr(settings, "REDIS_URL", "redis://localhost:6379/0")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


@pytest.mark.asyncio
async def test_readiness_check_returns_503_without_error_details_on_db_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _broken_session():
        raise RuntimeError("secret-db-password@internal-host:5432")
        yield

    monkeypatch.setattr(health_module, "async_session_maker", _broken_session)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "secret" not in response.text
    assert "5432" not in response.text


@pytest.mark.asyncio
async def test_readiness_check_returns_503_without_error_details_on_redis_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def _ok_session():
        yield SimpleNamespace(execute=AsyncMock(return_value=1))

    class _BrokenRedis:
        def __init__(self, _url: str, *, timeout_seconds: float = 1.0) -> None:
            self.timeout_seconds = timeout_seconds

        async def command(self, *_parts: str | float) -> str:
            raise RedisUnavailableError("secret-redis-host:6379 timeout")

    monkeypatch.setattr(health_module, "async_session_maker", _ok_session)
    monkeypatch.setattr(health_module, "AsyncRedisClient", _BrokenRedis)
    monkeypatch.setattr(settings, "REDIS_URL", "redis://localhost:6379/0")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "secret" not in response.text
    assert "6379" not in response.text


def test_production_startup_fail_fast_only_fires_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ENVIRONMENT=production fails fast on missing/localhost config without affecting dev/tests."""
    # Development / test environments remain completely unaffected even with blank or localhost values.
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "COHERE_API_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", "")
    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", "http://localhost:5173")
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/postgres")
    assert create_app() is not None

    # Production with missing keys and localhost URLs must fail fast without leaking any secret value.
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-secret-canary-do-not-leak")
    monkeypatch.setattr(settings, "COHERE_API_KEY", "")
    monkeypatch.setattr(settings, "SUPABASE_URL", "")
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", "")
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", "")

    with pytest.raises(RuntimeError) as exc_info:
        create_app()
    msg = str(exc_info.value)
    assert "DATABASE_URL" in msg
    assert "SUPABASE_URL" in msg
    assert "SUPABASE_JWT_SECRET" in msg
    assert "COHERE_API_KEY" in msg
    assert "ALLOWED_ORIGINS" in msg
    assert "ALLOWED_EMAIL_DOMAINS" in msg
    assert "OPENAI_API_KEY" not in msg
    assert "sk-secret-canary-do-not-leak" not in msg

    # Production with all required non-localhost values (and optional LANGFUSE_* unset) succeeds.
    monkeypatch.setattr(settings, "DATABASE_URL", "postgresql://user:pass@db.example.supabase.co:5432/postgres")
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", "prod-jwt-secret-value")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-prod-key")
    monkeypatch.setattr(settings, "COHERE_API_KEY", "cohere-prod-key")
    monkeypatch.setattr(settings, "ALLOWED_ORIGINS", "https://footnote.onrender.com")
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", "driftwood.example")
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "")
    assert create_app() is not None
