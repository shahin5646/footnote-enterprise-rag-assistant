import asyncio
import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.config import settings
from app.db.engine import async_session_maker
from app.resilience.redis_client import AsyncRedisClient

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint for liveness and monitoring."""
    return {"status": "ok", "version": settings.APP_VERSION}


@router.get("/health/ready", response_model=None)
async def readiness_check() -> dict[str, str] | JSONResponse:
    """Verify Postgres and Redis connectivity; return status only without error details."""
    try:
        async with asyncio.timeout(2.0):
            async with async_session_maker() as session:
                await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        logger.warning("Readiness check failed: postgres")
        return JSONResponse(status_code=503, content={"status": "unavailable"})

    redis_url = (settings.REDIS_URL or "").strip()
    if redis_url:
        try:
            pong = await AsyncRedisClient(redis_url, timeout_seconds=1.5).command("PING")
            if pong != "PONG":
                logger.warning("Readiness check failed: redis unexpected response")
                return JSONResponse(status_code=503, content={"status": "unavailable"})
        except Exception:  # noqa: BLE001
            logger.warning("Readiness check failed: redis")
            return JSONResponse(status_code=503, content={"status": "unavailable"})

    return {"status": "ready"}
