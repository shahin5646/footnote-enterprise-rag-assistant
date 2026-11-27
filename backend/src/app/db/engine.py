import re
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings

_WRITE_SQL_PATTERN = re.compile(
    r"^\s*(?:INSERT|UPDATE|DELETE|TRUNCATE|ALTER|DROP|CREATE)\b",
    re.IGNORECASE,
)


def assert_read_only_sql(statement: str) -> None:
    """Reject write DML/DDL statements on the read-only API DB engine (Part B B2)."""
    if _WRITE_SQL_PATTERN.match(statement or ""):
        raise PermissionError(
            "Read-only API database role cannot execute write/DDL statements against index or application tables."
        )


engine: AsyncEngine = create_async_engine(
    settings.async_database_url,
    echo=False,
    future=True,
    pool_pre_ping=True,
)

read_engine: AsyncEngine = create_async_engine(
    settings.async_read_database_url,
    echo=False,
    future=True,
    pool_pre_ping=True,
)


@event.listens_for(read_engine.sync_engine, "before_cursor_execute")
def _enforce_read_engine_read_only(
    _conn: Any,
    _cursor: Any,
    statement: str,
    _parameters: Any,
    _context: Any,
    _executemany: bool,
) -> None:
    assert_read_only_sql(statement)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

read_async_session_maker = async_sessionmaker(
    read_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession]:
    """FastAPI dependency for primary database session."""
    async with async_session_maker() as session:
        yield session


async def get_read_db() -> AsyncGenerator[AsyncSession]:
    """FastAPI dependency for read replica database session."""
    async with read_async_session_maker() as session:
        yield session
