import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.routes import admin, chat, feedback, health, sources, threads
from app.auth.service import fetch_supabase_jwks
from app.core.config import settings, validate_production_settings
from app.db.engine import engine, read_engine

_CORS_ALLOW_METHODS = ["GET", "POST", "DELETE", "OPTIONS"]
_CORS_ALLOW_HEADERS = ["Authorization", "Content-Type"]
_CORS_EXPOSE_HEADERS = ["X-Thread-Id", "Retry-After"]


async def _warm_engine_pool(target_engine: object) -> None:
    connect = getattr(target_engine, "connect", None)
    if not callable(connect):
        return
    with contextlib.suppress(Exception):
        async with asyncio.timeout(3.0):
            async with connect() as conn:  # type: ignore[misc]
                await conn.execute(text("SELECT 1"))


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Warm DB pools/JWKS outside test runs and dispose database pools on shutdown."""
    if "pytest" not in sys.modules:
        warm_tasks: list[object] = [
            _warm_engine_pool(read_engine),
            _warm_engine_pool(engine),
        ]
        if (settings.SUPABASE_URL or "").strip():
            warm_tasks.append(fetch_supabase_jwks())
        with contextlib.suppress(Exception):
            await asyncio.gather(*warm_tasks, return_exceptions=True)  # type: ignore[arg-type]
    try:
        yield
    finally:
        await read_engine.dispose()
        await engine.dispose()


def create_app() -> FastAPI:
    """FastAPI application factory."""
    validate_production_settings(settings)
    application = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )

    allowed_origins = [origin.strip() for origin in settings.ALLOWED_ORIGINS.split(",") if origin.strip()]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=_CORS_ALLOW_METHODS,
        allow_headers=_CORS_ALLOW_HEADERS,
        expose_headers=_CORS_EXPOSE_HEADERS,
    )

    application.include_router(health.router)
    application.include_router(chat.router)
    application.include_router(sources.router)
    application.include_router(threads.router)
    application.include_router(feedback.router)
    application.include_router(admin.router)

    return application


app = create_app()
