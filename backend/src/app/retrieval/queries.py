from collections.abc import Sequence

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.auth.scope import AccessScope
from app.db.models import Chunk, Filing
from app.ingestion.embed import EmbeddingClient
from app.retrieval.scope_filter import build_scope_filter

# Avoid transferring unused 1,536-dim vectors and tsvectors over remote Postgres links.
_DEFER_HEAVY_CHUNK_COLS = (defer(Chunk.embedding), defer(Chunk.tsv))


async def search_chunks(
    session: AsyncSession,
    query: str,
    scope: AccessScope,
    *,
    query_embedding: list[float] | None = None,
    limit: int = 10,
    enable_iterative_scan: bool = True,
    fiscal_year: int | None = None,
) -> Sequence[Chunk]:
    """Retrieve chunks matching query within the analyst's AccessScope.

    Non-negotiable rule: scope is a strictly required argument with no default.
    Coverage is enforced in the SQL WHERE clause before retrieval.
    Retrieval reads only filings with status == 'ready'.
    """
    if enable_iterative_scan:
        # Enable pgvector iterative scan for filtered index queries (introduced in pgvector 0.8.0)
        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order';"))
    else:
        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'off';"))

    scope_filter = build_scope_filter(scope)

    # Base query incorporating scope filter directly in SQL WHERE and only ready filings
    if query_embedding is not None:
        dist_expr = Chunk.embedding.cosine_distance(query_embedding).label("distance")
        stmt = (
            select(Chunk, dist_expr)
            .options(*_DEFER_HEAVY_CHUNK_COLS)
            .join(Filing, Chunk.filing_id == Filing.id)
            .where(Filing.status == "ready")
            .where(scope_filter)
        )
        if fiscal_year is not None:
            stmt = stmt.where(Filing.fiscal_year == fiscal_year)
        stmt = stmt.order_by(dist_expr).limit(limit)
        result = await session.execute(stmt)
        chunks: list[Chunk] = []
        for row in result.all():
            chunk = row[0]
            dist = float(row[1]) if row[1] is not None else None
            score = (1.0 - dist) if dist is not None else None
            chunk.distance = dist
            chunk.similarity_score = score
            chunks.append(chunk)
        return chunks
    else:
        stmt = (
            select(Chunk)
            .options(*_DEFER_HEAVY_CHUNK_COLS)
            .join(Filing, Chunk.filing_id == Filing.id)
            .where(Filing.status == "ready")
            .where(scope_filter)
        )
        if fiscal_year is not None:
            stmt = stmt.where(Filing.fiscal_year == fiscal_year)
        stmt = stmt.order_by(Chunk.created_at.desc()).limit(limit)
        result = await session.execute(stmt)
        return result.scalars().all()


async def vector_search_chunks(
    session: AsyncSession,
    query: str,
    scope: AccessScope,
    *,
    is_public_data: bool,
    query_embedding: list[float] | None = None,
    embedding_client: EmbeddingClient | None = None,
    limit: int = 10,
    enable_iterative_scan: bool = True,
    fiscal_year: int | None = None,
) -> Sequence[Chunk]:
    """Execute scoped vector search for a natural language query.

    1. Uses provided query_embedding or generates query vector via EmbeddingClient.embed_query
       (which strictly calls assert_egress_allowed).
    2. Executes scoped search_chunks with the vector and scope filter enforced directly in SQL.
    is_public_data is strictly required with no default.
    """
    if query_embedding is None:
        client = embedding_client or EmbeddingClient()
        query_embedding = await client.embed_query(query, is_public_data=is_public_data)
    return await search_chunks(
        session=session,
        query=query,
        scope=scope,
        query_embedding=query_embedding,
        limit=limit,
        enable_iterative_scan=enable_iterative_scan,
        fiscal_year=fiscal_year,
    )


def reciprocal_rank_fusion(
    ranked_lists: list[Sequence[Chunk]],
    k: int = 60,
    limit: int = 10,
) -> list[Chunk]:
    """Compute Reciprocal Rank Fusion over multiple ranked lists of chunks.

    Formula: RRF(d) = sum(1 / (k + r_i(d))) for each list where d appears at 1-based rank r_i(d).
    Ties broken by first list's rank (vector rank), then chunk ID.
    """
    scores: dict[str, float] = {}
    chunk_by_id: dict[str, Chunk] = {}
    vector_rank_by_id: dict[str, int] = {}

    for list_idx, ranked_list in enumerate(ranked_lists):
        for rank, chunk in enumerate(ranked_list, start=1):
            chunk_id = str(chunk.id)
            if chunk_id not in chunk_by_id:
                chunk_by_id[chunk_id] = chunk
            scores[chunk_id] = scores.get(chunk_id, 0.0) + (1.0 / (k + rank))
            if list_idx == 0 and chunk_id not in vector_rank_by_id:
                vector_rank_by_id[chunk_id] = rank

    sorted_ids = sorted(
        scores.keys(),
        key=lambda cid: (
            -scores[cid],
            vector_rank_by_id.get(cid, 9999),
            cid,
        ),
    )

    fused_chunks: list[Chunk] = []
    for cid in sorted_ids[:limit]:
        c = chunk_by_id[cid]
        c.rrf_score = scores[cid]
        fused_chunks.append(c)

    return fused_chunks


async def full_text_search_chunks(
    session: AsyncSession,
    query: str,
    scope: AccessScope,
    *,
    limit: int = 10,
    fiscal_year: int | None = None,
) -> Sequence[Chunk]:
    """Execute full-text keyword search using PostgreSQL websearch_to_tsquery.

    Enforces AccessScope directly in SQL WHERE clause before retrieval.
    Only searches filings with status == 'ready'.
    """
    if not query or not query.strip():
        return []

    scope_filter = build_scope_filter(scope)
    tsquery = func.websearch_to_tsquery("english", query.strip())
    rank_expr = func.ts_rank_cd(Chunk.tsv, tsquery).label("ts_rank")

    stmt = (
        select(Chunk, rank_expr)
        .options(*_DEFER_HEAVY_CHUNK_COLS)
        .join(Filing, Chunk.filing_id == Filing.id)
        .where(Filing.status == "ready")
        .where(scope_filter)
        .where(Chunk.tsv.op("@@")(tsquery))
    )
    if fiscal_year is not None:
        stmt = stmt.where(Filing.fiscal_year == fiscal_year)
    stmt = stmt.order_by(rank_expr.desc()).limit(limit)
    result = await session.execute(stmt)
    chunks: list[Chunk] = []
    for row in result.all():
        chunk = row[0]
        rank_val = float(row[1]) if row[1] is not None else 0.0
        chunk.ts_rank = rank_val
        chunks.append(chunk)
    return chunks


async def hybrid_search_chunks(
    session: AsyncSession,
    query: str,
    scope: AccessScope,
    *,
    is_public_data: bool,
    query_embedding: list[float] | None = None,
    embedding_client: EmbeddingClient | None = None,
    limit: int = 10,
    rrf_k: int = 60,
    enable_iterative_scan: bool = True,
    candidate_limit: int = 20,
    fiscal_year: int | None = None,
) -> Sequence[Chunk]:
    """Execute hybrid retrieval combining vector similarity and full-text keyword search with RRF.

    Non-negotiable rule 1: AccessScope is strictly required with no default.
    Both vector and full-text branches enforce AccessScope directly in the SQL WHERE clause.
    Reciprocal Rank Fusion (k=60) merges results. When full-text yields 0 rows (e.g. conversational
    phrasing or typos), RRF gracefully degrades to pure vector order.
    """
    effective_candidate_limit = max(limit * 2, candidate_limit)

    # 1. Vector Search Candidate List
    vector_candidates = await vector_search_chunks(
        session=session,
        query=query,
        scope=scope,
        is_public_data=is_public_data,
        query_embedding=query_embedding,
        embedding_client=embedding_client,
        limit=effective_candidate_limit,
        enable_iterative_scan=enable_iterative_scan,
        fiscal_year=fiscal_year,
    )

    # 2. Full-Text Search Candidate List
    keyword_candidates = await full_text_search_chunks(
        session=session,
        query=query,
        scope=scope,
        limit=effective_candidate_limit,
        fiscal_year=fiscal_year,
    )

    # 3. Fuse via Reciprocal Rank Fusion
    return reciprocal_rank_fusion(
        ranked_lists=[vector_candidates, keyword_candidates],
        k=rrf_k,
        limit=limit,
    )


async def chunks_by_ids_scoped(
    session: AsyncSession,
    chunk_ids: Sequence[str],
    scope: AccessScope,
    *,
    fiscal_year: int | None = None,
) -> list[Chunk]:
    """Re-fetch cached chunk IDs through SQL AccessScope and ready/non-withdrawn filing checks."""
    ordered_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in chunk_ids:
        cid = str(raw_id or "").strip()
        if cid and cid not in seen:
            seen.add(cid)
            ordered_ids.append(cid)
    if not ordered_ids:
        return []

    scope_filter = build_scope_filter(scope)
    stmt = (
        select(Chunk)
        .options(*_DEFER_HEAVY_CHUNK_COLS)
        .join(Filing, Chunk.filing_id == Filing.id)
        .where(Chunk.id.in_(ordered_ids))
        .where(Filing.status == "ready")
        .where(Filing.withdrawn_at.is_(None))
        .where(scope_filter)
    )
    if fiscal_year is not None:
        stmt = stmt.where(Filing.fiscal_year == fiscal_year)

    rows = (await session.execute(stmt)).scalars().all()
    by_id = {str(ch.id): ch for ch in rows}
    return [by_id[cid] for cid in ordered_ids if cid in by_id]
