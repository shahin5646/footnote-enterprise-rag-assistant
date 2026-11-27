"""Hermetic $0.00 tests for M7 exact & semantic cache, version keys, eval bypass, scope isolation, and invalidation."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.api.schemas import DoneEvent, StreamEvent
from app.auth.scope import AccessScope
from app.auth.service import get_current_scope
from app.cache.answer_cache import (
    AnswerCacheService,
    CachedSentence,
    build_cache_key,
    cosine_similarity,
    invalidate_cache_for_answer,
)
from app.core.config import settings
from app.db.engine import get_db
from app.db.models import AnswerCache, Chunk, Feedback, Message, Thread
from app.graph.graph import run_chat_graph
from app.graph.nodes.analyze import analyze_question
from app.graph.state import SubQuery
from app.main import create_app
from app.resilience.redis_client import AsyncRedisClient
from evals.run import evaluate_question


class _FakeRedisServer:
    """In-process loopback RESP2 Redis subset for hermetic exact-cache tests."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> AsyncRedisClient:
        async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while True:
                    hdr = await reader.readline()
                    if not hdr:
                        break
                    argc = int(hdr[1:-2])
                    parts: list[str] = []
                    for _ in range(argc):
                        ln = await reader.readline()
                        sz = int(ln[1:-2])
                        data = await reader.readexactly(sz)
                        await reader.readexactly(2)
                        parts.append(data.decode("utf-8"))
                    cmd = parts[0].upper()
                    if cmd == "GET":
                        val = self.kv.get(parts[1])
                        if val is None:
                            writer.write(b"$-1\r\n")
                        else:
                            b = val.encode("utf-8")
                            writer.write(f"${len(b)}\r\n".encode("ascii") + b + b"\r\n")
                    elif cmd == "SET":
                        self.kv[parts[1]] = parts[2]
                        writer.write(b"+OK\r\n")
                    elif cmd == "SADD":
                        s = self.sets.setdefault(parts[1], set())
                        added = 0
                        for m in parts[2:]:
                            if m not in s:
                                s.add(m)
                                added += 1
                        writer.write(f":{added}\r\n".encode("ascii"))
                    elif cmd == "SMEMBERS":
                        members = sorted(self.sets.get(parts[1], set()))
                        writer.write(f"*{len(members)}\r\n".encode("ascii"))
                        for m in members:
                            mb = m.encode("utf-8")
                            writer.write(f"${len(mb)}\r\n".encode("ascii") + mb + b"\r\n")
                    elif cmd == "DEL":
                        removed = 0
                        for k in parts[1:]:
                            if k in self.kv:
                                self.kv.pop(k)
                                removed += 1
                            if k in self.sets:
                                self.sets.pop(k)
                                removed += 1
                        writer.write(f":{removed}\r\n".encode("ascii"))
                    elif cmd == "EXPIRE":
                        writer.write(b":1\r\n")
                    else:
                        writer.write(b"+OK\r\n")
                    await writer.drain()
            finally:
                writer.close()

        self._server = await asyncio.start_server(_handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return AsyncRedisClient(f"redis://127.0.0.1:{self.port}/0")

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()


def _chunk(ticker: str, fy: int, page: int, text: str) -> Chunk:
    return Chunk(
        id=f"{ticker.lower()}_{fy}_p{page}_{uuid.uuid4().hex[:6]}",
        sector="Technology",
        filing_id=uuid.uuid4(),
        company_ticker=ticker,
        fiscal_year=fy,
        printed_page=page,
        section="Item 7",
        kind="text",
        header=f"{ticker} FY{fy}",
        text=text,
        metadata_={"form": "10-K", "source_url": "https://sec.gov/x"},
    )


@pytest.mark.asyncio
async def test_eval_bypasses_cache() -> None:
    srv = _FakeRedisServer()
    redis = await srv.start()
    try:
        cache_svc = AnswerCacheService(redis_client=redis, semantic_enabled=False)
        scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
        retriever_calls = {"n": 0}
        chunk = _chunk("AAPL", 2025, 23, "Apple iPhone net sales were $209,586 million in FY2025.")

        async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
            retriever_calls["n"] += 1
            return [chunk]

        async def _tokens(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
            yield "Apple iPhone net sales were $209,586 million in fiscal 2025 [P1]."

        # First live request populates exact cache.
        ev1: list[StreamEvent] = [
            ev
            async for ev in run_chat_graph(
                "What were Apple's iPhone net sales in fiscal 2025?",
                scope=scope,
                retriever=_retriever,
                token_stream_factory=_tokens,
                cache_service=cache_svc,
            )
        ]
        assert retriever_calls["n"] == 1
        assert any(isinstance(e, DoneEvent) and e.cached is False for e in ev1)

        # Second normal user request hits exact cache (0 retrieval calls).
        ev2: list[StreamEvent] = [
            ev
            async for ev in run_chat_graph(
                "What were Apple's iPhone net sales in fiscal 2025?",
                scope=scope,
                retriever=_retriever,
                token_stream_factory=_tokens,
                cache_service=cache_svc,
            )
        ]
        assert retriever_calls["n"] == 1
        assert any(isinstance(e, DoneEvent) and e.cached is True for e in ev2)

        # Eval run with bypass_cache=True skips cache and forces fresh retrieval/generation.
        ev3: list[StreamEvent] = [
            ev
            async for ev in run_chat_graph(
                "What were Apple's iPhone net sales in fiscal 2025?",
                scope=scope,
                retriever=_retriever,
                token_stream_factory=_tokens,
                cache_service=cache_svc,
                bypass_cache=True,
            )
        ]
        assert retriever_calls["n"] == 2
        assert any(isinstance(e, DoneEvent) and e.cached is False for e in ev3)
        assert cache_svc.stats.bypasses == 1

        # Verify evals.run.evaluate_question also honors bypass_cache=True cleanly.
        class _FakeEvalSession:
            async def execute(self, *_a, **_kw):
                raise AssertionError("Should not run vector query in test stub")

        await evaluate_question(
            {
                "id": "G_EVAL",
                "split": "dev",
                "type": "number_lookup",
                "risk": "high",
                "scenario": "normal",
                "question": "What were Apple's iPhone net sales in fiscal 2025?",
                "expected_behavior": "answer",
                "evidence": [{"ticker": "AAPL", "filing": "not_ingested_here", "primary_page": 23}],
            },
            session=_FakeEvalSession(),
            ingested_filings=set(),  # uningested -> skips SQL vector search after cache lookup
            mode="retrieval",
            cache_service=cache_svc,
            bypass_cache=True,
        )
        assert cache_svc.stats.bypasses == 2
    finally:
        await srv.stop()


@pytest.mark.security
@pytest.mark.asyncio
async def test_cache_not_shared_across_coverage_scopes() -> None:
    srv = _FakeRedisServer()
    redis = await srv.start()
    try:
        cache_svc = AnswerCacheService(redis_client=redis, semantic_enabled=False)
        scope_aapl = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
        scope_both = AccessScope(
            user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL", "MSFT"})
        )
        analyzed = analyze_question("What were Apple total net sales in 2025?", scope=scope_aapl)

        await cache_svc.store(
            scope=scope_aapl,
            analyzed=analyzed,
            sentences=[CachedSentence(text="Apple FY2025 sales were $416,161 million.", citations=[])],
        )
        hit_same = await cache_svc.lookup(scope=scope_aapl, analyzed=analyzed)
        assert hit_same is not None

        miss_diff_scope = await cache_svc.lookup(scope=scope_both, analyzed=analyzed)
        assert miss_diff_scope is None
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_version_change_produces_cache_miss() -> None:
    srv = _FakeRedisServer()
    redis = await srv.start()
    try:
        scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
        analyzed = analyze_question("What were Apple total net sales in 2025?", scope=scope)

        svc_v1 = AnswerCacheService(
            redis_client=redis,
            index_version="idx_v1",
            prompt_version="v2",
            model_version="gpt-5.4-mini-2026-03-17",
            semantic_enabled=False,
        )
        await svc_v1.store(
            scope=scope,
            analyzed=analyzed,
            sentences=[CachedSentence(text="Apple FY2025 net sales were $416,161 million.", citations=[])],
        )
        assert await svc_v1.lookup(scope=scope, analyzed=analyzed) is not None

        for idx_v, pr_v, mod_v in [
            ("idx_v2", "v2", "gpt-5.4-mini-2026-03-17"),
            ("idx_v1", "v3", "gpt-5.4-mini-2026-03-17"),
            ("idx_v1", "v2", "gpt-5.4-mini-next"),
        ]:
            changed = AnswerCacheService(
                redis_client=redis,
                index_version=idx_v,
                prompt_version=pr_v,
                model_version=mod_v,
                semantic_enabled=False,
            )
            assert await changed.lookup(scope=scope, analyzed=analyzed) is None
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_semantic_cache_identical_resolution_prevents_fy2023_vs_fy2024_false_hit() -> None:
    """Near-miss fiscal-year questions (even with cos_sim >= 0.99) never false-hit in semantic cache."""
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    a_2023 = analyze_question("What were Apple total net sales in fiscal 2023?", scope=scope)
    a_2024 = analyze_question("What were Apple total net sales in fiscal 2024?", scope=scope)

    # Synthetic unit embeddings simulating 0.992 similarity between FY2023 and FY2024 questions.
    vec_2023 = [1.0, 0.0] + [0.0] * 1534
    vec_2024 = [0.992, 0.126] + [0.0] * 1534
    assert cosine_similarity(vec_2023, vec_2024) >= 0.99

    stored_row = AnswerCache(
        id=uuid.uuid4(),
        cache_key=build_cache_key(
            scope=scope,
            question=a_2023.rewritten_question,
            resolved_companies=a_2023.resolved_tickers,
            resolved_fiscal_years=a_2023.resolved_fiscal_years,
            index_version="idx_v1",
            prompt_version="v2",
            model_version="m1",
        ),
        coverage_hash=scope.coverage_hash(),
        resolved_companies=["AAPL"],
        resolved_fiscal_years=[2023],
        question_text=a_2023.rewritten_question,
        question_embedding=vec_2023,
        answer_text=json.dumps([{"text": "Apple FY2023 sales were $383,285 million.", "citations": []}]),
        citations=[],
        index_version="idx_v1",
        prompt_version="v2",
        model_version="m1",
        hit_count=0,
        is_valid=True,
    )

    class _FakeSemSession:
        def __init__(self, row: AnswerCache) -> None:
            self.row = row
            self.committed = False

        async def execute(self, stmt: Any) -> Any:
            sql = str(stmt)
            if sql.strip().upper().startswith("UPDATE"):
                self.row.hit_count += 1
                return None
            # Check structural resolved_fiscal_years SQL equality param cleanly.
            params = stmt.compile().params
            wanted_years = next(
                (v for k, v in params.items() if "resolved_fiscal_years" in k), None
            )

            class _Res:
                def __init__(self, item: tuple[AnswerCache, float] | None) -> None:
                    self._item = item

                def first(self) -> tuple[AnswerCache, float] | None:
                    return self._item

            if self.row.is_valid and wanted_years == self.row.resolved_fiscal_years:
                dist = 1.0 - cosine_similarity(vec_2023, self.row.question_embedding)
                return _Res((self.row, dist))
            return _Res(None)

        async def commit(self) -> None:
            self.committed = True

    svc = AnswerCacheService(
        redis_client=None,
        index_version="idx_v1",
        prompt_version="v2",
        model_version="m1",
        semantic_enabled=True,
        semantic_threshold=0.96,
    )
    sess = _FakeSemSession(stored_row)

    # FY2024 near-miss query MUST miss due to structural resolved_fiscal_years equality.
    miss_2024 = await svc.lookup(scope=scope, analyzed=a_2024, query_embedding=vec_2024, session=sess)  # type: ignore[arg-type]
    assert miss_2024 is None

    # Same resolved company + FY with matching threshold hits cleanly.
    hit_2023 = await svc.lookup(scope=scope, analyzed=a_2023, query_embedding=vec_2024, session=sess)  # type: ignore[arg-type]
    assert hit_2023 is not None
    assert hit_2023.layer == "semantic"
    assert stored_row.hit_count == 1


@pytest.mark.asyncio
async def test_incomplete_answers_and_thumbs_down_invalidation() -> None:
    srv = _FakeRedisServer()
    redis = await srv.start()
    try:
        cache_svc = AnswerCacheService(redis_client=redis, semantic_enabled=False)
        scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
        chunk = _chunk("AAPL", 2025, 23, "Apple iPhone net sales were $209,586 million in FY2025.")

        async def _ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
            return [chunk]

        async def _toks(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
            yield "Apple iPhone net sales were $209,586 million in FY2025 [P1]. "
            yield "Services net sales were $109,158 million in FY2025 [P1]."

        # Truncated answer at token cap must NEVER be stored in cache.
        _ = [
            ev
            async for ev in run_chat_graph(
                "What were Apple's iPhone net sales in fiscal 2025?",
                scope=scope,
                retriever=_ret,
                token_stream_factory=_toks,
                cache_service=cache_svc,
                max_generation_tokens=11,
            )
        ]
        assert cache_svc.stats.stores == 0

        # Complete answer stores, then ticker invalidation clears exact Redis cache.
        async def _tok_ok(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
            yield "Apple iPhone net sales were $209,586 million in FY2025 [P1]."

        _ = [
            ev
            async for ev in run_chat_graph(
                "What were Apple's iPhone net sales in fiscal 2025?",
                scope=scope,
                retriever=_ret,
                token_stream_factory=_tok_ok,
                cache_service=cache_svc,
            )
        ]
        assert cache_svc.stats.stores == 1
        assert await cache_svc.invalidate_tickers(["AAPL"]) >= 1

        analyzed = analyze_question("What were Apple's iPhone net sales in fiscal 2025?", scope=scope)
        assert await cache_svc.lookup(scope=scope, analyzed=analyzed) is None

        # Thumbs-down via /feedback marks matching AnswerCache row is_valid=False.
        msg_id = uuid.uuid4()
        cache_row = AnswerCache(
            id=uuid.uuid4(),
            cache_key="k_fb_1",
            coverage_hash=scope.coverage_hash(),
            resolved_companies=["AAPL"],
            resolved_fiscal_years=[2025],
            question_text="Q",
            answer_text=json.dumps([{"text": "Cached wrong sentence.", "citations": []}]),
            citations=[],
            index_version="idx_v1",
            prompt_version="v2",
            model_version="m1",
            is_valid=True,
        )
        msg = Message(id=msg_id, thread_id=uuid.uuid4(), role="assistant", content="Cached wrong sentence.")

        class _FbSession:
            def add(self, o: Any) -> None:
                if getattr(o, "id", None) is None:
                    o.id = uuid.uuid4()

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                return None

            async def execute(self, stmt: Any) -> Any:
                s = str(stmt)

                class _R:
                    def __init__(self, items: list[Any]) -> None:
                        self._items = items

                    def scalar_one_or_none(self) -> Any:
                        return self._items[0] if self._items else None

                    def scalars(self) -> _R:
                        return self

                    def all(self) -> list[Any]:
                        return self._items

                if "FROM messages" in s:
                    return _R([msg])
                if "FROM answer_cache" in s:
                    return _R([cache_row])
                return _R([])

        fb_sess = _FbSession()
        invalidated = await invalidate_cache_for_answer(
            fb_sess,  # type: ignore[arg-type]
            answer_text="Cached wrong sentence.",
            redis_client=redis,
        )
        assert invalidated == 1
        assert cache_row.is_valid is False

        # Also exercise POST /feedback route rating=-1 end to end.
        cache_row.is_valid = True
        app = create_app()

        async def _fb_db():
            yield fb_sess

        app.dependency_overrides[get_current_scope] = lambda: scope
        app.dependency_overrides[get_db] = _fb_db
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.post("/feedback", json={"message_id": str(msg_id), "rating": -1})
            assert resp.status_code == 201
        assert cache_row.is_valid is False
        _ = (Thread, Feedback)
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_semantic_cache_reads_on_read_session_and_writes_on_write_session() -> None:
    """Semantic cache SELECTs on read_session while hit_count UPDATE and INSERT use write_session."""
    from app.db.engine import assert_read_only_sql

    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    analyzed = analyze_question("What were Apple total net sales in fiscal 2025?", scope=scope)
    vec = [1.0] + [0.0] * 1535
    entry = AnswerCache(
        id=uuid.uuid4(),
        cache_key=build_cache_key(
            scope=scope,
            question=analyzed.rewritten_question,
            resolved_companies=analyzed.resolved_tickers,
            resolved_fiscal_years=analyzed.resolved_fiscal_years,
            index_version="idx_v1",
            prompt_version="v2",
            model_version="m1",
        ),
        coverage_hash=scope.coverage_hash(),
        resolved_companies=["AAPL"],
        resolved_fiscal_years=[2025],
        question_text=analyzed.rewritten_question,
        question_embedding=vec,
        answer_text=json.dumps([{"text": "Apple FY2025 sales were $416,161 million.", "citations": []}]),
        citations=[],
        index_version="idx_v1",
        prompt_version="v2",
        model_version="m1",
        hit_count=0,
        is_valid=True,
    )

    class _ReadOnlySession:
        async def execute(self, stmt: Any) -> Any:
            assert_read_only_sql(str(stmt))

            class _Res:
                def first(self) -> tuple[AnswerCache, float]:
                    return (entry, 0.0)

            return _Res()

    class _WriteSession:
        def __init__(self) -> None:
            self.writes: list[str] = []
            self.added: list[Any] = []
            self.commits = 0

        def add(self, obj: Any) -> None:
            self.added.append(obj)

        async def execute(self, stmt: Any) -> Any:
            sql = str(stmt)
            self.writes.append(sql)

            class _Res:
                def scalar_one_or_none(self) -> Any:
                    return None

            return _Res()

        async def commit(self) -> None:
            self.commits += 1

    read_sess = _ReadOnlySession()
    write_sess = _WriteSession()
    svc = AnswerCacheService(
        redis_client=None,
        index_version="idx_v1",
        prompt_version="v2",
        model_version="m1",
        semantic_enabled=True,
        semantic_threshold=0.96,
    )

    hit = await svc.lookup(
        scope=scope,
        analyzed=analyzed,
        query_embedding=vec,
        session=read_sess,  # type: ignore[arg-type]
        write_session=write_sess,  # type: ignore[arg-type]
    )
    assert hit is not None
    assert len(write_sess.writes) == 1
    assert write_sess.commits == 1

    await svc.store(
        scope=scope,
        analyzed=analyzed,
        sentences=[CachedSentence(text="Apple FY2025 sales were $416,161 million.", citations=[])],
        query_embedding=vec,
        session=write_sess,  # type: ignore[arg-type]
    )
    assert len(write_sess.added) == 1
    assert write_sess.commits == 2


@pytest.mark.asyncio
async def test_stored_idx_v1_row_missed_under_default_idx_v2() -> None:
    """Stored idx_v1/idx_v2 AnswerCache rows must not be returned when default index_version is idx_v3."""
    assert settings.CACHE_INDEX_VERSION == "idx_v3"
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    analyzed = analyze_question("What were Apple total net sales in fiscal 2025?", scope=scope)
    vec = [1.0] + [0.0] * 1535
    legacy_row = AnswerCache(
        id=uuid.uuid4(),
        cache_key=build_cache_key(
            scope=scope,
            question=analyzed.rewritten_question,
            resolved_companies=analyzed.resolved_tickers,
            resolved_fiscal_years=analyzed.resolved_fiscal_years,
            index_version="idx_v1",
            prompt_version=settings.CACHE_PROMPT_VERSION,
            model_version=settings.OPENAI_CHAT_MODEL,
        ),
        coverage_hash=scope.coverage_hash(),
        resolved_companies=["AAPL"],
        resolved_fiscal_years=[2025],
        question_text=analyzed.rewritten_question,
        question_embedding=vec,
        answer_text=json.dumps([{"text": "Old cached text.", "citations": []}]),
        citations=[],
        index_version="idx_v1",
        prompt_version=settings.CACHE_PROMPT_VERSION,
        model_version=settings.OPENAI_CHAT_MODEL,
        hit_count=0,
        is_valid=True,
    )

    class _IndexVersionCheckSession:
        def __init__(self, row: AnswerCache) -> None:
            self.row = row
            self.queried_index_version: Any = None

        async def execute(self, stmt: Any) -> Any:
            params = stmt.compile().params
            wanted_idx = next((v for k, v in params.items() if "index_version" in k), None)
            self.queried_index_version = wanted_idx

            class _Res:
                def __init__(self, item: tuple[AnswerCache, float] | None) -> None:
                    self._item = item

                def first(self) -> tuple[AnswerCache, float] | None:
                    return self._item

            if self.row.is_valid and wanted_idx == self.row.index_version:
                return _Res((self.row, 0.0))
            return _Res(None)

    sess = _IndexVersionCheckSession(legacy_row)
    svc = AnswerCacheService(
        redis_client=None,
        semantic_enabled=True,
        semantic_threshold=0.96,
    )
    assert svc.index_version == "idx_v3"
    hit = await svc.lookup(
        scope=scope,
        analyzed=analyzed,
        query_embedding=vec,
        session=sess,  # type: ignore[arg-type]
    )
    assert hit is None
    assert sess.queried_index_version == "idx_v3"


@pytest.mark.asyncio
async def test_semantic_cache_disabled_by_default_in_test_env() -> None:
    """Conftest defaults SEMANTIC_CACHE_ENABLED/EQUIV=False unless a test overrides them."""
    assert settings.SEMANTIC_CACHE_ENABLED is False
    assert settings.SEMANTIC_CACHE_EQUIV_ENABLED is False
    assert settings.SEMANTIC_CACHE_TTL_SECONDS == 86400
    assert settings.SEMANTIC_CACHE_THRESHOLD == 0.90
    assert settings.SEMANTIC_CACHE_CANDIDATE_THRESHOLD == 0.72


@pytest.mark.asyncio
async def test_analyze_resolves_filing_types_and_documents_paraphrase_strict_miss() -> None:
    """10-K/annual/fiscal year -> ('10-K',); quarter/Q1-Q4/10-Q -> ('10-Q',); unspecified -> ()."""
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    baseline = analyze_question(
        "What export-control-related risks to its business did NVIDIA disclose in the 10-K covering the year ended January 28, 2024?",
        scope=scope,
    )
    p1 = analyze_question(
        "How did NVIDIA describe export control threats to its operations in its FY2024 10-K?",
        scope=scope,
    )
    p2 = analyze_question(
        "In NVIDIA's 2024 annual report, what risks did export restrictions pose to its business?",
        scope=scope,
    )
    p3 = analyze_question(
        "What business risks from export restrictions were disclosed in NVIDIA's fiscal year 2024 filing?",
        scope=scope,
    )
    p4_strict_miss = analyze_question(
        "According to NVIDIA's fiscal 2024 filing, how could shifts in U.S. export regulations hurt the company?",
        scope=scope,
    )
    quarterly = analyze_question(
        "What did NVIDIA disclose in Q2 2024 10-Q?",
        scope=scope,
    )

    assert baseline.resolved_tickers == ("NVDA",)
    assert baseline.resolved_fiscal_years == (2024,)
    assert baseline.resolved_filing_types == ("10-K",)
    assert p1.resolved_filing_types == ("10-K",)
    assert p2.resolved_filing_types == ("10-K",)
    assert p3.resolved_filing_types == ("10-K",)
    # Strict miss: "fiscal 2024 filing" omits "fiscal year" / "annual" / "10-K".
    assert p4_strict_miss.resolved_filing_types == ()
    assert quarterly.resolved_filing_types == ("10-Q",)


class _InMemorySemanticStoreSession:
    """Offline Postgres AnswerCache substitute applying hard SQL filter parity + cosine ranking."""

    def __init__(self, rows: list[AnswerCache] | None = None) -> None:
        self.rows: list[AnswerCache] = list(rows or [])
        self.select_calls = 0

    def add(self, row: AnswerCache) -> None:
        if getattr(row, "id", None) is None:
            row.id = uuid.uuid4()
        self.rows.append(row)

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def execute(self, stmt: Any) -> Any:
        sql = str(stmt)
        params = stmt.compile().params
        if sql.strip().upper().startswith("UPDATE"):
            target_id = next((v for k, v in params.items() if "id_" in k), None)
            hit_val = next((v for k, v in params.items() if "hit_count" in k), None)
            for row in self.rows:
                if target_id is None or row.id == target_id:
                    row.hit_count = int(hit_val) if hit_val is not None else (row.hit_count or 0) + 1
            return None

        if "WHERE answer_cache.cache_key =" in sql:
            ck = next((v for k, v in params.items() if "cache_key" in k), None)
            match = next((r for r in self.rows if r.cache_key == ck), None)

            class _KeyRes:
                def __init__(self, item: AnswerCache | None) -> None:
                    self._item = item

                def scalar_one_or_none(self) -> AnswerCache | None:
                    return self._item

            return _KeyRes(match)

        self.select_calls += 1
        cov = params.get("coverage_hash_1")
        idx = params.get("index_version_1")
        prompt = params.get("prompt_version_1")
        model = params.get("model_version_1")
        companies = params.get("resolved_companies_1")
        years = params.get("resolved_fiscal_years_1")
        forms = params.get("resolved_filing_types_1")
        cutoff = next((v for k, v in params.items() if "created_at" in k), None)
        q_vec = next(
            (v for v in params.values() if isinstance(v, list) and len(v) == 1536),
            None,
        )

        candidates: list[tuple[AnswerCache, float]] = []
        for row in self.rows:
            if not row.is_valid or row.question_embedding is None:
                continue
            if row.coverage_hash != cov or row.index_version != idx:
                continue
            if row.prompt_version != prompt or row.model_version != model:
                continue
            if row.resolved_companies != companies or row.resolved_fiscal_years != years:
                continue
            if row.resolved_filing_types != forms:
                continue
            if cutoff is not None and row.created_at is not None and row.created_at < cutoff:
                continue
            dist = 1.0 - cosine_similarity(list(q_vec or []), list(row.question_embedding))
            candidates.append((row, dist))
        candidates.sort(key=lambda pair: pair[1])

        class _SemRes:
            def __init__(self, ranked: list[tuple[AnswerCache, float]]) -> None:
                self._ranked = ranked

            def first(self) -> tuple[AnswerCache, float] | None:
                return self._ranked[0] if self._ranked else None

            def all(self) -> list[tuple[AnswerCache, float]]:
                return list(self._ranked)

        return _SemRes(candidates[:3])


@pytest.mark.asyncio
async def test_exact_hit_skips_embed_and_paraphrase_hits_semantic_with_identical_payload(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Exact Redis hit spends 0 embed_query calls; paraphrase misses exact and hits semantic."""
    from datetime import UTC, datetime

    monkeypatch.setattr(settings, "SEMANTIC_CACHE_ENABLED", True)
    srv = _FakeRedisServer()
    redis = await srv.start()
    sem_db = _InMemorySemanticStoreSession()
    try:
        cache_svc = AnswerCacheService(
            redis_client=redis,
            semantic_enabled=True,
            semantic_threshold=0.93,
            record_global_metrics=False,
        )
        scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())

        def _basis_vec(theta: float = 0.0) -> list[float]:
            import math

            return [math.cos(theta), math.sin(theta)] + [0.0] * 1534

        vectors = {
            "what export-control-related risks to its business did nvidia disclose in the 10-k covering the year ended january 28, 2024?": _basis_vec(
                0.0
            ),
            # cos(0.30 rad) = 0.9553 >= 0.93 (paraphrase hit)
            "how did nvidia describe export control threats to its operations in its fy2024 10-k?": _basis_vec(
                0.30
            ),
            # cos(0.35 rad) = 0.9394 >= 0.93, but different resolved_filing_types () -> strict miss
            "according to nvidia's fiscal 2024 filing, how could shifts in u.s. export regulations hurt the company?": _basis_vec(
                0.35
            ),
            # Orthogonal different topic -> similarity 0.0 -> miss
            "how much did nvidia spend on supply chain risks in fy2024 10-k?": _basis_vec(1.5707963),
            # Same-topic NVDA FY2023 -> hard scope miss despite identical embedding vector
            "what export-control-related risks did nvidia disclose in its fy2023 10-k?": _basis_vec(
                0.0
            ),
            # Covered second company AMZN -> hard scope miss despite identical embedding vector
            "what export-control-related risks did amazon disclose in its fy2024 10-k?": _basis_vec(
                0.0
            ),
        }
        embed_calls: list[str] = []
        retriever_calls = 0

        class _Embedder:
            async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
                assert is_public_data is True
                embed_calls.append(query)
                return vectors.get(query.strip().lower(), _basis_vec(1.5707963))

        async def _ret(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
            nonlocal retriever_calls
            retriever_calls += 1
            tkr = sq.ticker
            fy = sq.fiscal_year or 2024
            return [
                _chunk(
                    tkr,
                    fy,
                    26,
                    f"{tkr} Item 1A FY{fy}: New export controls may restrict advanced GPU shipments.",
                )
            ]

        async def _toks(_a: int, _q: str, ch: list[Chunk]) -> AsyncIterator[str]:
            tkr = ch[0].company_ticker
            fy = ch[0].fiscal_year
            yield f"{tkr} disclosed export-control risks in FY{fy} [P1]."

        baseline_q = "What export-control-related risks to its business did NVIDIA disclose in the 10-K covering the year ended January 28, 2024?"
        paraphrase_1 = "How did NVIDIA describe export control threats to its operations in its FY2024 10-K?"
        strict_miss_p4 = "According to NVIDIA's fiscal 2024 filing, how could shifts in U.S. export regulations hurt the company?"

        with caplog.at_level("INFO", logger="app.cache.answer_cache"):
            # 1. Baseline: misses exact & semantic, runs full pipeline, stores to Redis + pgvector.
            ev_base = [
                ev
                async for ev in run_chat_graph(
                    baseline_q,
                    scope=scope,
                    retriever=_ret,
                    token_stream_factory=_toks,
                    cache_service=cache_svc,
                    cache_embedder=_Embedder(),
                    cache_session=sem_db,  # type: ignore[arg-type]
                )
            ]
            assert retriever_calls == 1
            assert len(embed_calls) == 1
            assert cache_svc.stats.stores == 1
            base_sents = [e for e in ev_base if getattr(e, "type", None) == "sentence"]
            assert len(base_sents) == 1

            # 2. Exact repeat: hits Redis, spends ZERO embed_query calls and ZERO retriever calls!
            ev_exact = [
                ev
                async for ev in run_chat_graph(
                    baseline_q,
                    scope=scope,
                    retriever=_ret,
                    token_stream_factory=_toks,
                    cache_service=cache_svc,
                    cache_embedder=_Embedder(),
                    cache_session=sem_db,  # type: ignore[arg-type]
                )
            ]
            assert retriever_calls == 1
            assert len(embed_calls) == 1
            assert cache_svc.stats.exact_hits == 1
            assert ev_exact[-1].cached is True

            # 3. Paraphrase 1: misses Redis exact, embeds once, hits semantic cache with identical citations!
            ev_sem = [
                ev
                async for ev in run_chat_graph(
                    paraphrase_1,
                    scope=scope,
                    retriever=_ret,
                    token_stream_factory=_toks,
                    cache_service=cache_svc,
                    cache_embedder=_Embedder(),
                    cache_session=sem_db,  # type: ignore[arg-type]
                )
            ]
            assert retriever_calls == 1
            assert len(embed_calls) == 2
            assert cache_svc.stats.semantic_hits == 1
            sem_sents = [e for e in ev_sem if getattr(e, "type", None) == "sentence"]
            assert [(s.text, [c.model_dump() for c in s.citations]) for s in sem_sents] == [
                (s.text, [c.model_dump() for c in s.citations]) for s in base_sents
            ]
            assert ev_sem[-1].cached is True
            assert "layer=semantic" in caplog.text
            assert "similarity=" in caplog.text
            assert "matched_question=" in caplog.text

            # 4. Near-misses must NEVER hit baseline NVDA FY2024 10-K row!
            # Scope-mismatched queries miss even with identical baseline vec (sim=1.0).
            for nm_q in (
                strict_miss_p4,
                "What export-control-related risks did NVIDIA disclose in its FY2023 10-K?",
                "What export-control-related risks did Amazon disclose in its FY2024 10-K?",
            ):
                analyzed_nm = analyze_question(nm_q, scope=scope)
                miss = await cache_svc.lookup_semantic(
                    scope=scope,
                    analyzed=analyzed_nm,
                    query_embedding=_basis_vec(0.0),
                    session=sem_db,  # type: ignore[arg-type]
                )
                assert miss is None, f"Unexpected false semantic hit for scope near-miss: {nm_q}"

            # Same-scope different-topic query misses via orthogonal cosine distance (< threshold).
            diff_topic_q = "How much did NVIDIA spend on supply chain risks in FY2024 10-K?"
            analyzed_topic = analyze_question(diff_topic_q, scope=scope)
            assert (
                await cache_svc.lookup_semantic(
                    scope=scope,
                    analyzed=analyzed_topic,
                    query_embedding=vectors[diff_topic_q.lower()],
                    session=sem_db,  # type: ignore[arg-type]
                )
                is None
            )

            # 5. Direct AMD scope isolation check (bypasses external-company refusal at analyze).
            from app.graph.state import AnalyzeResult

            amd_analyzed = AnalyzeResult(
                status="resolvable",
                original_question=baseline_q,
                rewritten_question=baseline_q,
                resolved_tickers=("AMD",),
                resolved_fiscal_years=(2024,),
                resolved_filing_types=("10-K",),
            )
            assert (
                await cache_svc.lookup_semantic(
                    scope=scope,
                    analyzed=amd_analyzed,
                    query_embedding=_basis_vec(0.0),
                    session=sem_db,  # type: ignore[arg-type]
                )
                is None
            )

            # 6. TTL expiry rejects stale row even with identical scope & vector.
            from datetime import timedelta

            sem_db.rows[0].created_at = datetime.now(UTC) - timedelta(seconds=90_000)
            p1_analyzed = analyze_question(paraphrase_1, scope=scope)
            assert (
                await cache_svc.lookup_semantic(
                    scope=scope,
                    analyzed=p1_analyzed,
                    query_embedding=_basis_vec(0.30),
                    session=sem_db,  # type: ignore[arg-type]
                )
                is None
            )
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_semantic_threshold_boundary_and_fail_safe_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boundary 0.839 misses, 0.841 hits; IDK/refusal not stored; embed/DB error falls back cleanly."""
    import math

    monkeypatch.setattr(settings, "SEMANTIC_CACHE_ENABLED", True)
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    analyzed = analyze_question(
        "What export-control-related risks to its business did NVIDIA disclose in the 10-K covering FY2024?",
        scope=scope,
    )
    sem_db = _InMemorySemanticStoreSession()
    svc = AnswerCacheService(
        redis_client=None,
        semantic_enabled=True,
        semantic_threshold=0.84,
        record_global_metrics=False,
    )
    base_vec = [1.0] + [0.0] * 1535
    await svc.store(
        scope=scope,
        analyzed=analyzed,
        sentences=[CachedSentence(text="NVDA disclosed export controls.", citations=[])],
        query_embedding=base_vec,
        session=sem_db,  # type: ignore[arg-type]
    )

    def _vec_with_cos(cos_val: float) -> list[float]:
        return [cos_val, math.sqrt(max(0.0, 1.0 - cos_val * cos_val))] + [0.0] * 1534

    assert (
        await svc.lookup_semantic(
            scope=scope,
            analyzed=analyzed,
            query_embedding=_vec_with_cos(0.839),
            session=sem_db,  # type: ignore[arg-type]
        )
        is None
    )
    hit = await svc.lookup_semantic(
        scope=scope,
        analyzed=analyzed,
        query_embedding=_vec_with_cos(0.841),
        session=sem_db,  # type: ignore[arg-type]
    )
    assert hit is not None and hit.layer == "semantic"

    # IDK and refusal never populate semantic cache.
    async def _empty_ret(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return []

    async def _idk_toks(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        yield "I don't know."

    prior_rows = len(sem_db.rows)
    _ = [
        ev
        async for ev in run_chat_graph(
            "What were NVIDIA gaming sales in FY2024 10-K?",
            scope=scope,
            retriever=_empty_ret,
            token_stream_factory=_idk_toks,
            cache_service=svc,
            cache_session=sem_db,  # type: ignore[arg-type]
        )
    ]
    assert len(sem_db.rows) == prior_rows

    # Failing embedder + failing DB fall back safely to full pipeline with normal answer.
    class _BrokenEmbedder:
        async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
            raise RuntimeError("embed down")

    async def _ret_ok(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [_chunk("NVDA", 2024, 26, "NVDA FY2024 10-K export control risk disclosure.")]

    async def _toks_ok(_a: int, _q: str, _c: list[Chunk]) -> AsyncIterator[str]:
        yield "NVDA disclosed export control risks in FY2024 [P1]."

    ev_fallback = [
        ev
        async for ev in run_chat_graph(
            "What export control risks did NVIDIA disclose in FY2024 10-K?",
            scope=scope,
            retriever=_ret_ok,
            token_stream_factory=_toks_ok,
            cache_service=svc,
            cache_embedder=_BrokenEmbedder(),
            cache_session=sem_db,  # type: ignore[arg-type]
        )
    ]
    assert svc.stats.semantic_errors >= 1
    assert isinstance(ev_fallback[-1], DoneEvent) and ev_fallback[-1].cached is False


@pytest.mark.asyncio
async def test_worker_invalidation_and_admin_cache_metrics_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker invalidates Redis+Postgres; GET /admin/cache/metrics is partner-gated."""
    from app.cache.answer_cache import reset_cache_metrics
    from app.ingestion.worker import invalidate_answer_cache_for_ticker

    reset_cache_metrics()
    srv = _FakeRedisServer()
    redis = await srv.start()
    try:
        cache_svc = AnswerCacheService(
            redis_client=redis,
            semantic_enabled=True,
            record_global_metrics=True,
        )
        scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
        analyzed = analyze_question("NVDA FY2024 10-K export risks", scope=scope)
        sem_db = _InMemorySemanticStoreSession()
        vec = [1.0] + [0.0] * 1535
        await cache_svc.store(
            scope=scope,
            analyzed=analyzed,
            sentences=[CachedSentence(text="NVDA export risks.", citations=[])],
            query_embedding=vec,
            session=sem_db,  # type: ignore[arg-type]
        )
        assert await cache_svc.lookup_exact(scope=scope, analyzed=analyzed) is not None

        class _WorkerSess:
            async def execute(self, stmt: Any) -> Any:
                s = str(stmt)
                if "UPDATE answer_cache" in s:
                    for r in sem_db.rows:
                        r.is_valid = False

                    class _Res:
                        rowcount = len(sem_db.rows)

                    return _Res()
                return None

            def add(self, obj: Any) -> None:
                return None

            async def flush(self) -> None:
                return None

        inv_count = await invalidate_answer_cache_for_ticker(
            _WorkerSess(),  # type: ignore[arg-type]
            "NVDA",
            reason="reingested",
            redis_client=redis,
        )
        assert inv_count >= 1
        assert await cache_svc.lookup_exact(scope=scope, analyzed=analyzed) is None
        assert all(not r.is_valid for r in sem_db.rows)

        # Verify GET /admin/cache/metrics auth & payload
        app = create_app()
        analyst_scope = AccessScope(
            user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"NVDA"})
        )
        app.dependency_overrides[get_current_scope] = lambda: analyst_scope
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r403 = await client.get("/admin/cache/metrics")
            assert r403.status_code == 403

        app.dependency_overrides[get_current_scope] = lambda: scope
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r200 = await client.get("/admin/cache/metrics")
            assert r200.status_code == 200
            data = r200.json()
            assert data["exact_hits"] >= 1
            assert data["exact_misses"] >= 1
            assert data["stores"] >= 1
    finally:
        reset_cache_metrics()
        await srv.stop()


@pytest.mark.asyncio
async def test_canonicalize_cache_query_preserves_grammar_and_metrics() -> None:
    """Grammar-preserving cache normalization keeps entities, metrics, and product qualifiers intact."""
    from app.cache.answer_cache import canonicalize_cache_query

    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    q_base = analyze_question(
        "What export-control-related risks to its business   did NVIDIA disclose in FY2024?",
        scope=scope,
    )
    q_iphone = analyze_question(
        "How did Apple's iPhone net sales change in fiscal 2025?",
        scope=scope,
    )
    q_services = analyze_question(
        "How did Apple's Services net sales change in fiscal 2025?",
        scope=scope,
    )

    c_base = canonicalize_cache_query(q_base.original_question, q_base)
    c_iphone = canonicalize_cache_query(q_iphone.original_question, q_iphone)
    c_services = canonicalize_cache_query(q_services.original_question, q_services)

    assert "  " not in c_base
    assert "nvidia" in c_base.lower() and "export-control-related" in c_base.lower()
    assert "iPhone" in c_iphone and "Services" not in c_iphone
    assert "Services" in c_services and "iPhone" not in c_services


@pytest.mark.asyncio
async def test_corpus_aware_resolved_filing_types() -> None:
    """Unspecified form resolves to ('10-K',) only when corpus has single form ready for target."""
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    q_unspec = "According to NVIDIA's fiscal 2024 filing, how could shifts in U.S. export regulations hurt the company?"
    q_explicit_10q = "What risks did NVIDIA report in Q2 2024 10-Q?"

    # 10-K-only corpus resolves unspecified FY2024 query to ('10-K',).
    single_form = analyze_question(
        q_unspec,
        scope=scope,
        available_forms_by_ticker={"NVDA": ("10-K",), "NVDA:2024": ("10-K",)},
    )
    assert single_form.resolved_filing_types == ("10-K",)

    # Mixed 10-K + 10-Q corpus keeps unspecified query at () to prevent cross-form mix-ups.
    mixed_form = analyze_question(
        q_unspec,
        scope=scope,
        available_forms_by_ticker={"NVDA": ("10-K", "10-Q"), "NVDA:2024": ("10-K", "10-Q")},
    )
    assert mixed_form.resolved_filing_types == ()

    # Explicit 10-Q always stays ('10-Q',) even if hints are passed.
    explicit = analyze_question(
        q_explicit_10q,
        scope=scope,
        available_forms_by_ticker={"NVDA": ("10-K",), "NVDA:2024": ("10-K",)},
    )
    assert explicit.resolved_filing_types == ("10-Q",)


@pytest.mark.asyncio
async def test_two_stage_semantic_equivalence_gate_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """High sim hits directly (0 equiv calls); gray zone calls equiv gate and rejects non-equiv."""
    import math

    monkeypatch.setattr(settings, "SEMANTIC_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "SEMANTIC_CACHE_EQUIV_ENABLED", True)

    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    sem_db = _InMemorySemanticStoreSession()
    svc = AnswerCacheService(
        redis_client=None,
        semantic_enabled=True,
        semantic_threshold=0.90,
        candidate_threshold=0.78,
        equiv_enabled=True,
        record_global_metrics=False,
    )

    def _vec(theta: float) -> list[float]:
        return [math.cos(theta), math.sin(theta)] + [0.0] * 1534

    q_geo = "What geopolitical risks did NVIDIA disclose in its FY2024 10-K?"
    q_exp = "What export-control-related risks did NVIDIA disclose in its FY2024 10-K?"
    await svc.store(
        scope=scope,
        analyzed=analyze_question(q_geo, scope=scope),
        sentences=[CachedSentence(text="NVDA geopolitical risk summary.", citations=[])],
        query_embedding=_vec(0.45),  # cos(0.45 - 0.10) = 0.939; cos(0.45 - 0.0) ~= 0.900
        session=sem_db,  # type: ignore[arg-type]
    )
    await svc.store(
        scope=scope,
        analyzed=analyze_question(q_exp, scope=scope),
        sentences=[CachedSentence(text="NVDA export-control risk summary.", citations=[])],
        query_embedding=_vec(0.60),  # cos(0.60 - 0.0) = 0.825 (inside 0.78..0.90 gray zone!)
        session=sem_db,  # type: ignore[arg-type]
    )

    # Set incoming vec at theta=0.05 -> geo cos(0.40)=0.9211 (direct if >=0.90), use threshold 0.90:
    # Actually place geo at 0.56 (cos=0.847) and exp at 0.60 (cos=0.825) so BOTH sit in gray zone!
    sem_db.rows[0].question_embedding = _vec(0.56)

    equiv_log: list[tuple[str, str]] = []

    async def _equiv(inc_q: str, cached_q: str) -> bool:
        equiv_log.append((inc_q, cached_q))
        return "export" in cached_q.lower()

    analyzed_paraphrase = analyze_question(
        "In NVIDIA's 2024 annual report, how could export restrictions hurt the business?",
        scope=scope,
    )
    # Candidate 1 (geo, sim=0.847) rejected by equiv gate; candidate 2 (exp, sim=0.825) accepted!
    hit = await svc.lookup_semantic(
        scope=scope,
        analyzed=analyzed_paraphrase,
        query_embedding=_vec(0.0),
        session=sem_db,  # type: ignore[arg-type]
        equivalence_checker=_equiv,
    )
    assert hit is not None
    assert hit.sentences[0].text == "NVDA export-control risk summary."
    assert len(equiv_log) == 2
    assert svc.stats.equiv_calls == 2
    assert svc.stats.equiv_rejects == 1
    assert svc.stats.equiv_accepts == 1

    # Exception in equivalence checker fails closed (miss, increments semantic_errors).
    async def _broken_equiv(_inc: str, _cand: str) -> bool:
        raise RuntimeError("equiv model down")

    miss_err = await svc.lookup_semantic(
        scope=scope,
        analyzed=analyzed_paraphrase,
        query_embedding=_vec(0.0),
        session=sem_db,  # type: ignore[arg-type]
        equivalence_checker=_broken_equiv,
    )
    assert miss_err is None
    assert svc.stats.semantic_errors >= 1

    # Direct high-similarity hit (>= 0.90) skips equiv checker completely (0 calls).
    prev_calls = svc.stats.equiv_calls
    direct_hit = await svc.lookup_semantic(
        scope=scope,
        analyzed=analyzed_paraphrase,
        query_embedding=_vec(0.60),  # sim=1.0 against exp row >= 0.90
        session=sem_db,  # type: ignore[arg-type]
        equivalence_checker=_equiv,
    )
    assert direct_hit is not None
    assert svc.stats.equiv_calls == prev_calls


@pytest.mark.asyncio
async def test_spend_cap_exhausted_allows_exact_redis_hit_and_rejects_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When DailySpendLimiter is exhausted, Tier 1 exact Redis hit serves $0; miss still returns 429."""
    from app.api.routes.chat import get_chat_graph_runner
    from app.resilience.rate_limit import (
        DailySpendLimiter,
        GlobalConcurrencyGuard,
        SlidingWindowRateLimiter,
        get_concurrency_guard,
        get_daily_spend_limiter,
        get_rate_limiter,
    )
    from app.safety.bulk_extraction import BulkExtractionDetector, get_bulk_detector

    srv = _FakeRedisServer()
    redis = await srv.start()
    try:
        monkeypatch.setattr(settings, "REDIS_URL", f"redis://127.0.0.1:{srv.port}/0")
        scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
        q_exact = "What were Apple total net sales in fiscal 2025?"
        q_miss = "What were Microsoft total net sales in fiscal 2025?"

        # Seed exact Redis cache for q_exact.
        cache_svc = AnswerCacheService(redis_client=redis, semantic_enabled=False)
        await cache_svc.store(
            scope=scope,
            analyzed=analyze_question(q_exact, scope=scope),
            sentences=[CachedSentence(text="Apple FY2025 net sales were $416,161 million.", citations=[])],
        )

        # Exhaust DailySpendLimiter ($0.06 >= $0.05 cap).
        exhausted_limiter = DailySpendLimiter(cap_usd=0.05, redis_client=None)
        await exhausted_limiter.record_spend(0.04)
        assert (await exhausted_limiter.check_allowed()).allowed is False

        class _MinimalChatSession:
            def __init__(self) -> None:
                self.added: list[Any] = []

            def add(self, obj: Any) -> None:
                if getattr(obj, "id", None) is None:
                    obj.id = uuid.uuid4()
                self.added.append(obj)

            async def flush(self) -> None:
                return None

            async def commit(self) -> None:
                return None

            async def execute(self, _stmt: Any) -> Any:
                class _R:
                    def scalar_one_or_none(self) -> None:
                        return None

                    def all(self) -> list[Any]:
                        return []

                return _R()

        fake_db = _MinimalChatSession()
        app = create_app()
        app.dependency_overrides[get_current_scope] = lambda: scope
        app.dependency_overrides[get_db] = lambda: fake_db
        app.dependency_overrides[get_rate_limiter] = lambda: SlidingWindowRateLimiter(
            rpm=100, daily_budget=1000, redis_client=None
        )
        app.dependency_overrides[get_daily_spend_limiter] = lambda: exhausted_limiter
        app.dependency_overrides[get_concurrency_guard] = lambda: GlobalConcurrencyGuard(max_concurrent=5)
        app.dependency_overrides[get_bulk_detector] = lambda: BulkExtractionDetector(max_requests=50)

        async def _cached_runner(
            q: str, sc: AccessScope, _hist: list[dict[str, str]], _rs: Any
        ) -> AsyncIterator[StreamEvent]:
            hit = await cache_svc.lookup_exact(scope=sc, analyzed=analyze_question(q, scope=sc))
            assert hit is not None
            yield DoneEvent(cached=True, mode="normal", trace_id=None)

        app.dependency_overrides[get_chat_graph_runner] = lambda: _cached_runner

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # 1. Exact Redis hit succeeds with 200 OK even though spend cap is exhausted!
            r_hit = await client.post("/chat/stream", json={"question": q_exact})
            assert r_hit.status_code == 200

            # 2. Cache miss still returns HTTP 429 + Retry-After BEFORE persisting a message!
            saved_before = len(fake_db.added)
            r_miss = await client.post("/chat/stream", json={"question": q_miss})
            assert r_miss.status_code == 429
            assert "Retry-After" in r_miss.headers
            assert len(fake_db.added) == saved_before
    finally:
        await srv.stop()
