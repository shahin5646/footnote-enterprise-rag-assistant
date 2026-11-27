"""Scoped source-passage endpoint for the citation panel (Rule 2 & Rule 4)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.schemas import SourceChunkResponse
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.db.engine import get_read_db
from app.db.models import Chunk, Filing
from app.resilience.rate_limit import (
    SlidingWindowRateLimiter,
    get_rate_limiter,
    raise_rate_limited,
)
from app.retrieval.rerank import enforce_access_scope_on_chunks
from app.retrieval.scope_filter import build_scope_filter
from app.safety.bulk_extraction import BulkExtractionDetector, cap_source_text, get_bulk_detector

router = APIRouter(prefix="/sources", tags=["sources"])

_NOT_FOUND_DETAIL = "Source passage not found."


async def fetch_scoped_source_chunk(
    chunk_id: str,
    *,
    scope: AccessScope,
    session: AsyncSession,
) -> SourceChunkResponse:
    """Fetch a single source chunk strictly inside AccessScope; raise HTTP 404 on miss or forbidden."""
    stmt = (
        select(Chunk, Filing)
        .options(defer(Chunk.embedding), defer(Chunk.tsv))
        .join(Filing, Chunk.filing_id == Filing.id)
        .where(Chunk.id == chunk_id)
        .where(Filing.status == "ready")
        .where(build_scope_filter(scope))
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL)

    chunk: Chunk = row[0]
    filing: Filing = row[1]

    # Defense-in-depth exit gate before returning chunk text.
    try:
        enforce_access_scope_on_chunks([chunk], scope=scope, context_label="source_endpoint")
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND_DETAIL) from exc

    meta = chunk.metadata_ if isinstance(chunk.metadata_, dict) else {}
    return SourceChunkResponse(
        chunk_id=chunk.id,
        company=chunk.company_ticker,
        form=str(meta.get("form") or filing.form),
        fiscal_year=int(chunk.fiscal_year),
        printed_page=int(chunk.printed_page),
        section=chunk.section,
        kind=chunk.kind,
        header=chunk.header,
        text=cap_source_text(chunk.text),
        source_url=str(meta.get("source_url") or ""),
    )


@router.get("/chunks/{chunk_id}", response_model=SourceChunkResponse)
async def get_source_chunk(
    chunk_id: str,
    scope: Annotated[AccessScope, Depends(get_current_scope)],
    session: Annotated[AsyncSession, Depends(get_read_db)],
    rate_limiter: Annotated[SlidingWindowRateLimiter, Depends(get_rate_limiter)],
    bulk_detector: Annotated[BulkExtractionDetector, Depends(get_bulk_detector)],
) -> SourceChunkResponse:
    """Return passage text and metadata for the source panel; 404 for both missing and out-of-coverage."""
    rl = await rate_limiter.check_and_record(scope.user_id)
    if not rl.allowed:
        raise_rate_limited(rl.retry_after_seconds)
    await bulk_detector.enforce(
        scope.user_id,
        target_key=f"chunk:{chunk_id}",
        endpoint="/sources/chunks",
    )
    return await fetch_scoped_source_chunk(chunk_id, scope=scope, session=session)
