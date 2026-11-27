"""Offline characterization tests pinning current behavior before Phase 2 refactors ($0.00).

Stores derived hashes, counts, flags, and synthetic inputs only — zero SEC filing prose (Rule 6).
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.auth.scope import AccessScope
from app.db.models import Chunk
from app.graph.graph import run_chat_graph
from app.graph.nodes.generate import format_chunk_passage
from app.graph.state import SubQuery
from app.grounding.numbers import compute_facts_for_passages, verify_numbers_grounded
from app.grounding.stream_validator import validate_sentence
from app.retrieval.rerank import expand_table_parts
from evals.run import replay_eval_results

BACKEND_DIR = Path(__file__).resolve().parents[2]
FIXTURES_DIR = BACKEND_DIR / "tests" / "fixtures"


def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _sha12(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _make_synthetic_chunk(
    cid: str,
    ticker: str,
    fy: int,
    page: int,
    text: str,
    *,
    kind: str = "text",
    table_group: str | None = None,
    table_part: int | None = None,
    units: str | None = None,
) -> Chunk:
    meta: dict[str, object] = {
        "form": "10-K",
        "accession": f"0000000000-{str(fy)[-2:]}-000001",
    }
    if units:
        meta["units"] = units
    chunk = Chunk(
        id=cid,
        filing_id=uuid.uuid4(),
        sector="technology",
        company_ticker=ticker,
        fiscal_year=fy,
        printed_page=page,
        section="Item 7",
        kind=kind,
        table_group=table_group,
        table_part=table_part,
        header=f"{ticker} | 10-K | FY{fy} | Item 7",
        text=text,
        metadata_=meta,
    )
    return chunk


def test_compute_facts_for_ci_table_chunks_derived_signature() -> None:
    """Pin compute_facts_for_passages outputs on committed CI table chunks via derived hashes."""
    with gzip.open(FIXTURES_DIR / "ci_chunks.json.gz", "rb") as f:
        raw = json.loads(f.read().decode("utf-8"))

    chunks = [
        SimpleNamespace(
            id=c["id"],
            company_ticker=c["company_ticker"],
            fiscal_year=c["fiscal_year"],
            printed_page=c["printed_page"],
            section=c["section"],
            kind=c["kind"],
            header=c["header"],
            text=c["text"],
            metadata_=c.get("metadata", {}),
        )
        for c in raw
        if c.get("kind") == "table"
    ]
    facts = compute_facts_for_passages(chunks)
    sig = [
        (
            f.ticker,
            f.fiscal_year_a,
            f.fiscal_year_b,
            f.value_a_str,
            f.value_b_str,
            f.diff_str,
            f.pct_change_str,
            _sha12(f.summary_line),
        )
        for f in facts
    ]
    assert len(chunks) == 129
    assert len(sig) == 6
    assert _sha16(json.dumps(sig)) == "84b0207cfa0a085b"


def test_replay_fixture_number_check_derived_signature() -> None:
    """Pin verify_numbers_grounded outcomes across ci_replay_fixture items by hash and counts."""
    with gzip.open(FIXTURES_DIR / "ci_chunks.json.gz", "rb") as f:
        raw = json.loads(f.read().decode("utf-8"))
    with open(FIXTURES_DIR / "ci_replay_fixture.json", encoding="utf-8") as f:
        replay_items = json.load(f)

    chunk_map = {}
    passages = {}
    for c in raw:
        ns = SimpleNamespace(
            id=c["id"],
            company_ticker=c["company_ticker"],
            fiscal_year=c["fiscal_year"],
            printed_page=c["printed_page"],
            section=c["section"],
            kind=c["kind"],
            header=c["header"],
            text=c["text"],
            metadata_=c.get("metadata", {}),
        )
        chunk_map[c["id"]] = ns
        passages[c["id"]] = format_chunk_passage(ns)

    sig = []
    for it in replay_items:
        cids = it["chunk_ids"]
        p_texts = [passages[cid] for cid in cids]
        c_objs = [chunk_map[cid] for cid in cids]
        res = verify_numbers_grounded(it["answer"], p_texts, cited_chunks=c_objs)
        sig.append(
            (
                it["id"],
                res.is_verified,
                len(res.answer_numbers),
                _sha12(json.dumps(res.grounded_numbers)),
                _sha12(json.dumps([c.formula for c in res.calculated_numbers])),
                len(res.unverified_numbers),
            )
        )

    assert sig == [
        ("G01", True, 5, "6cd4200471df", "4f53cda18c2b", 0),
        ("G03", True, 4, "4a1fa3d4f96c", "4f53cda18c2b", 0),
        ("G04", True, 4, "ec1e7e214513", "4f53cda18c2b", 0),
        ("G16", True, 5, "44327a81b98a", "82c00678046b", 0),
    ]


def test_stream_validator_and_numbers_see_identical_cited_chunks_subset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Record chunks seen at stream_validator:357 vs numbers:926 when sentence cites a reordered subset."""
    import app.grounding.numbers as numbers_mod
    import app.grounding.stream_validator as sv_mod

    orig_compute = numbers_mod.compute_facts_for_passages
    seen_sv: list[list[str]] = []
    seen_num: list[list[str]] = []

    def _spy_sv(chunks, *, question=None):
        seen_sv.append([str(getattr(c, "id", "")) for c in chunks])
        return orig_compute(chunks, question=question)

    def _spy_num(chunks, *, question=None):
        seen_num.append([str(getattr(c, "id", "")) for c in chunks])
        return orig_compute(chunks, question=question)

    monkeypatch.setattr(sv_mod, "compute_facts_for_passages", _spy_sv)
    monkeypatch.setattr(numbers_mod, "compute_facts_for_passages", _spy_num)

    c1 = _make_synthetic_chunk(
        "syn-1",
        "AAPL",
        2021,
        10,
        "(In millions)\nWidget sales | $100\n",
        kind="table",
        units="(In millions)",
    )
    c2 = _make_synthetic_chunk(
        "syn-2",
        "AAPL",
        2025,
        12,
        "(In millions)\nWidget sales | $150\n",
        kind="table",
        units="(In millions)",
    )
    c3 = _make_synthetic_chunk(
        "syn-3",
        "MSFT",
        2025,
        15,
        "(In millions)\nOther sales | $200\n",
        kind="table",
        units="(In millions)",
    )
    scope = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())

    # Cite P2 then P1 from a 3-chunk prompt while stating a derived $50 difference (triggers Pass 3 at numbers.py:926).
    sent = "Widget sales grew by $50 million from $100 million in fiscal 2021 to $150 million in fiscal 2025 [P2][P1]."
    res = validate_sentence(sent, [c1, c2, c3], scope=scope)
    assert res.is_valid is True
    assert seen_sv == [["syn-2", "syn-1"]]
    assert seen_num == [["syn-2", "syn-1"]]
    assert seen_sv == seen_num


@pytest.mark.asyncio
async def test_graph_sse_sequence_characterization() -> None:
    """Pin end-to-end SSE event sequence for happy duplicate-filtered, withheld, idk, and safe modes."""
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    chunk = _make_synthetic_chunk(
        "syn-graph-1",
        "AAPL",
        2025,
        11,
        "Synthetic alpha product revenue was $250 million in fiscal 2025.",
    )

    async def _retriever(_sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [chunk]

    async def _verified_claim(_s: str, _p: list[str]):
        from app.grounding.stream_validator import ClaimSupportResult

        return ClaimSupportResult(supported=True, claim_check_ms=1.0)

    async def _happy_tokens(_attempt: int, _q: str, _ch: list[Chunk]) -> AsyncIterator[str]:
        yield "Synthetic alpha product revenue was $250 million in fiscal 2025 [P1]. "
        yield "Synthetic alpha product revenue was $250 million in fiscal 2025 [P1]."

    events_happy = [
        ev
        async for ev in run_chat_graph(
            "What was AAPL revenue in FY2025?",
            scope=scope,
            retriever=_retriever,
            token_stream_factory=_happy_tokens,
            claim_verifier=_verified_claim,
        )
    ]
    assert [e.type for e in events_happy] == ["status", "status", "sentence", "done"]
    assert events_happy[2].type == "sentence"
    assert _sha12(events_happy[2].text) == "178b9976ec73"

    # Abstention routes to IdkEvent without emitting ungrounded text.
    async def _idk_tokens(_attempt: int, _q: str, _ch: list[Chunk]) -> AsyncIterator[str]:
        yield "I couldn't find that in the filings I can access."

    events_idk = [
        ev
        async for ev in run_chat_graph(
            "What was AAPL backlog in FY2025?",
            scope=scope,
            retriever=_retriever,
            token_stream_factory=_idk_tokens,
            claim_verifier=_verified_claim,
        )
    ]
    assert [e.type for e in events_idk] == ["status", "status", "idk", "done"]

    # Kill-switch safe mode skips LLM generator and emits notice + done(mode="safe").
    events_safe = [
        ev
        async for ev in run_chat_graph(
            "What was AAPL revenue in FY2025?",
            scope=scope,
            retriever=_retriever,
            token_stream_factory=_happy_tokens,
            safe_mode_retriever=_retriever,
            kill_switch=True,
        )
    ]
    assert [e.type for e in events_safe] == ["status", "notice", "sentence", "done"]
    assert events_safe[1].kind == "safe_mode"
    assert events_safe[3].mode == "safe"


@pytest.mark.asyncio
async def test_expand_table_parts_multi_group_characterization() -> None:
    """Pin expand_table_parts chunk order across multiple table groups plus plain chunks."""
    fid = uuid.uuid4()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))

    g1_p1 = _make_synthetic_chunk("g1-p1", "AAPL", 2025, 20, "T1P1", kind="table", table_group="grp1", table_part=1)
    g1_p1.filing_id = fid
    g1_p2 = _make_synthetic_chunk("g1-p2", "AAPL", 2025, 21, "T1P2", kind="table", table_group="grp1", table_part=2)
    g1_p2.filing_id = fid

    g2_p1 = _make_synthetic_chunk("g2-p1", "AAPL", 2025, 30, "T2P1", kind="table", table_group="grp2", table_part=1)
    g2_p1.filing_id = fid
    g2_p2 = _make_synthetic_chunk("g2-p2", "AAPL", 2025, 31, "T2P2", kind="table", table_group="grp2", table_part=2)
    g2_p2.filing_id = fid

    plain = _make_synthetic_chunk("plain-1", "AAPL", 2025, 10, "Plain narrative")
    plain.filing_id = fid

    r1 = MagicMock()
    r1.scalars.return_value.all.return_value = [g1_p1, g1_p2]
    r2 = MagicMock()
    r2.scalars.return_value.all.return_value = [g2_p1, g2_p2]
    session = AsyncMock()
    session.execute.side_effect = [r1, r2]

    out = await expand_table_parts(session, [g1_p2, plain, g2_p1, g1_p1], scope=scope)
    assert [c.id for c in out] == ["g1-p1", "g1-p2", "plain-1", "g2-p1", "g2-p2"]
    assert session.execute.call_count == 2


@pytest.mark.asyncio
async def test_eval_replay_20261126_derived_signature() -> None:
    """Pin offline $0.00 eval replay output hashes against local 20261126 replay artifact when present."""
    replay_path = BACKEND_DIR / "evals" / "results" / "20261126_082955_71235e9.json"
    if not replay_path.is_file():
        pytest.skip(f"Eval replay artifact missing at {replay_path} (results/replay_cache gitignored)")
    res, summ, *_ = await replay_eval_results(replay_path, dataset="golden_v1")
    rsig = [
        (
            r.question_id,
            r.numeric_grounding,
            r.unit_check_valid,
            r.is_idk,
            r.withheld,
            _sha12(r.answer),
            len(r.citations),
            len(r.unverified_numbers),
        )
        for r in res
    ]
    assert len(rsig) == 13
    assert _sha16(json.dumps(rsig)) == "b78f4d140e027cfe"
    dev_summ = dataclasses.asdict(summ["dev"])
    assert dev_summ["evaluable_questions"] == 13
    assert dev_summ["numeric_grounding_pass_count"] == 7
    assert dev_summ["unit_check_pass_count"] == 7
    assert dev_summ["wrong_fiscal_year_count"] == 1
    assert dev_summ["golden_facts_pass_count"] == 4
    assert dev_summ["mean_faithfulness"] == pytest.approx(4 / 13)
    assert dev_summ["numeric_exactness_rate"] == pytest.approx(6 / 13)


def test_prompt_loaders_return_immutable_tuples_and_clear_cleanly() -> None:
    """Verify prompt loaders return immutable tuple[str, str] and reset via cache_clear()."""
    from app.graph.nodes.claim_check import load_claim_check_prompt
    from app.graph.nodes.generate import load_qa_prompt

    qa_a = load_qa_prompt("v3")
    qa_b = load_qa_prompt("v3")
    cc_a = load_claim_check_prompt("v1")
    assert isinstance(qa_a, tuple) and all(isinstance(s, str) for s in qa_a)
    assert isinstance(cc_a, tuple) and all(isinstance(s, str) for s in cc_a)
    assert qa_a is qa_b

    prompts_dir = BACKEND_DIR / "src" / "app" / "prompts"
    tmp_prompt = prompts_dir / "qa.__cache_check_tmp__.yaml"
    try:
        tmp_prompt.write_text('system_prompt: "first"\nuser_template: "{question}"\n', encoding="utf-8")
        assert load_qa_prompt("__cache_check_tmp__") == ("first", "{question}")
        tmp_prompt.write_text('system_prompt: "second"\nuser_template: "{question}"\n', encoding="utf-8")
        load_qa_prompt.cache_clear()
        assert load_qa_prompt("__cache_check_tmp__") == ("second", "{question}")
    finally:
        tmp_prompt.unlink(missing_ok=True)
        load_qa_prompt.cache_clear()


def test_numbers_grounding_stages_and_unit_scaling_characterization() -> None:
    """Pin Pass 1/2/3 verify_numbers_grounded and verify_table_number_units outcomes on synthetic chunks."""
    from app.grounding.numbers import verify_table_number_units

    t_thousands = _make_synthetic_chunk(
        "num-th",
        "AAPL",
        2025,
        10,
        "(In thousands)\nWidget revenue | $500,000\nCost | $300,000\n",
        kind="table",
        units="(In thousands)",
    )
    t_m1 = _make_synthetic_chunk(
        "num-m1",
        "AAPL",
        2021,
        11,
        "(In millions)\nWidget revenue | $100\n",
        kind="table",
        units="(In millions)",
    )
    t_m2 = _make_synthetic_chunk(
        "num-m2",
        "AAPL",
        2025,
        12,
        "(In millions)\nWidget revenue | $150\n",
        kind="table",
        units="(In millions)",
    )

    p_th = format_chunk_passage(t_thousands)
    p_m1 = format_chunk_passage(t_m1)
    p_m2 = format_chunk_passage(t_m2)

    # Pass 1 exact/vacuous, Pass 2 table unit scaling, Pass 3 cross-chunk delta + pct, and year edge case.
    res_vacuous = verify_numbers_grounded("The filing did not disclose widget volume.", [p_th])
    res_th_scaled = verify_numbers_grounded(
        "Widget revenue was $500 million in fiscal 2025.", [p_th], cited_chunks=[t_thousands]
    )
    res_unit_bad = verify_table_number_units("Widget revenue was $500,000 in 2025.", [t_thousands.text])
    res_unit_ok = verify_table_number_units(
        "Widget revenue was $500,000 thousand in 2025.", [t_thousands.text]
    )
    res_delta = verify_numbers_grounded(
        "Widget revenue rose $50 million (50%) from $100 million in fiscal 2021 to $150 million in fiscal 2025.",
        [p_m1, p_m2],
        cited_chunks=[t_m1, t_m2],
    )
    res_year_currency = verify_numbers_grounded("Widget revenue was $2025 in fiscal 2025.", [p_m2])

    sig = (
        (res_vacuous.is_verified, len(res_vacuous.grounded_numbers), list(res_vacuous.unverified_numbers)),
        (res_th_scaled.is_verified, len(res_th_scaled.grounded_numbers), list(res_th_scaled.unverified_numbers)),
        (res_unit_bad.is_valid, list(res_unit_bad.unscaled_table_numbers)),
        (res_unit_ok.is_valid, list(res_unit_ok.unscaled_table_numbers)),
        (res_delta.is_verified, len(res_delta.calculated_numbers), list(res_delta.unverified_numbers)),
        (res_year_currency.is_verified, list(res_year_currency.unverified_numbers)),
    )
    assert sig == (
        (True, 0, []),
        (True, 2, []),
        (False, ["$500,000"]),
        (True, []),
        (True, 2, []),
        (False, ["$2025"]),
    )


@pytest.mark.asyncio
async def test_graph_empty_threshold_partial_and_dropped_traces_characterization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin merge_node & rerank_node empty, threshold, partial, and dropped-target events and traces."""
    from app.core.config import settings
    from app.retrieval.rerank import RerankOutcome

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    c24 = _make_synthetic_chunk("c24", "AAPL", 2024, 10, "Synthetic revenue $100 million in fiscal 2024.")
    c25 = _make_synthetic_chunk("c25", "AAPL", 2025, 11, "Synthetic revenue $120 million in fiscal 2025.")

    async def _verified_claim(_s: str, _p: list[str]):
        from app.grounding.stream_validator import ClaimSupportResult

        return ClaimSupportResult(supported=True, claim_check_ms=1.0)

    async def _tokens_24(_a: int, _q: str, _ch: list[Chunk]) -> AsyncIterator[str]:
        yield "Synthetic revenue was $100 million in fiscal 2024 [P1]."

    # 1. Both sub-queries empty -> retrieval_empty trace + IdkEvent + DoneEvent.
    traces_empty: list[dict[str, object]] = []
    monkeypatch.setattr(settings, "RERANK_PER_SUBQUERY_ENABLED", True)
    evs_empty = [
        ev
        async for ev in run_chat_graph(
            "What was AAPL revenue in FY2025?",
            scope=scope,
            retriever=AsyncMock(return_value=[]),
            token_stream_factory=_tokens_24,
            claim_verifier=_verified_claim,
            on_retrieval_trace=traces_empty.append,
        )
    ]
    assert [e.type for e in evs_empty] == ["status", "status", "idk", "done"]
    assert traces_empty[0]["reason"] == "retrieval_empty"
    assert traces_empty[0]["missing_targets"] == ["AAPL FY2025"]

    # 2. Threshold empty tested under both per-subquery and pooled rerank modes.
    evs_by_mode: dict[bool, tuple[list[str], str, list[str]]] = {}
    for per_sq in (True, False):
        monkeypatch.setattr(settings, "RERANK_PER_SUBQUERY_ENABLED", per_sq)
        t_box: list[dict[str, object]] = []

        async def _drop_all(_q: str, ch: list[Chunk], _sc: AccessScope) -> RerankOutcome:
            return RerankOutcome(chunks=[], latency_ms=2.0, fallback_used=False, metadata={})

        evs = [
            ev
            async for ev in run_chat_graph(
                "What was AAPL revenue in FY2025?",
                scope=scope,
                retriever=AsyncMock(return_value=[c25]),
                reranker=_drop_all,
                token_stream_factory=_tokens_24,
                claim_verifier=_verified_claim,
                on_retrieval_trace=t_box.append,
            )
        ]
        evs_by_mode[per_sq] = (
            [e.type for e in evs],
            str(t_box[0]["reason"]),
            list(t_box[0]["missing_targets"]),  # type: ignore[arg-type]
        )
    assert evs_by_mode[True] == (["status", "status", "idk", "done"], "rerank_threshold_empty", ["AAPL FY2025"])
    assert evs_by_mode[False] == (["status", "status", "idk", "done"], "rerank_threshold_empty", ["AAPL FY2025"])

    # 3. Partial retrieval empty (no reranker) + post-rerank target dropped (both modes).
    async def _partial_ret(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [c24] if sq.fiscal_year == 2024 else []

    traces_part: list[dict[str, object]] = []
    evs_part = [
        ev
        async for ev in run_chat_graph(
            "Compare AAPL revenue in FY2024 and FY2025.",
            scope=scope,
            retriever=_partial_ret,
            token_stream_factory=_tokens_24,
            claim_verifier=_verified_claim,
            on_retrieval_trace=traces_part.append,
        )
    ]
    assert [e.type for e in evs_part] == ["status", "status", "notice", "sentence", "done"]
    assert traces_part[0]["reason"] == "partial_retrieval_empty"
    assert traces_part[0]["missing_targets"] == ["AAPL FY2025"]

    async def _both_ret(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [c24] if sq.fiscal_year == 2024 else [c25]

    for per_sq in (True, False):
        monkeypatch.setattr(settings, "RERANK_PER_SUBQUERY_ENABLED", per_sq)
        t_drop: list[dict[str, object]] = []

        async def _keep_24_only(_q: str, ch: list[Chunk], _sc: AccessScope) -> RerankOutcome:
            return RerankOutcome(chunks=[c for c in ch if c.fiscal_year == 2024], latency_ms=2.0, metadata={})

        evs_drop = [
            ev
            async for ev in run_chat_graph(
                "Compare AAPL revenue in FY2024 and FY2025.",
                scope=scope,
                retriever=_both_ret,
                reranker=_keep_24_only,
                token_stream_factory=_tokens_24,
                claim_verifier=_verified_claim,
                on_retrieval_trace=t_drop.append,
            )
        ]
        notices = [e for e in evs_drop if e.type == "notice"]
        assert len(notices) == 1
        assert "after relevance filtering" in notices[0].message
        assert t_drop[0]["reason"] == "rerank_target_dropped"
        assert t_drop[0]["missing_targets"] == ["AAPL FY2025"]


@pytest.mark.asyncio
async def test_rerank_payload_and_multiticker_table_expansion_characterization() -> None:
    """Pin Cohere request JSON, 0.40 score threshold, and multi-ticker graph table expansion."""
    import httpx

    from app.core.config import settings
    from app.retrieval.rerank import rerank_chunks, reset_cumulative_rerank_spend

    reset_cumulative_rerank_spend()
    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL", "MSFT"}))
    c_aapl = _make_synthetic_chunk("a-1", "AAPL", 2025, 10, "Apple alpha.", table_group="tg-a", table_part=1)
    c_msft = _make_synthetic_chunk("m-1", "MSFT", 2025, 20, "Microsoft beta.", table_group="tg-m", table_part=1)
    captured_payloads: list[dict[str, object]] = []

    def _cohere_handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"results": [{"index": 0, "relevance_score": 0.40}, {"index": 1, "relevance_score": 0.3999}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_cohere_handler)) as client:
        kept, _, _ = await rerank_chunks(
            query="revenue",
            chunks=[c_aapl, c_msft],
            scope=scope,
            top_n=10,
            client=client,
        )
    assert len(captured_payloads) == 1
    assert captured_payloads[0] == {
        "model": settings.COHERE_RERANK_MODEL,
        "query": "revenue",
        "documents": ["AAPL | 10-K | FY2025 | Item 7\n\nApple alpha.", "MSFT | 10-K | FY2025 | Item 7\n\nMicrosoft beta."],
        "top_n": 2,
        "return_documents": False,
    }
    assert [c.id for c in kept] == ["a-1"]

    # Multi-ticker graph table_expander runs per ticker and decrements sibling scores by 1e-6.
    c_aapl.text = "Apple widget revenue was $100 million."
    c_aapl.relevance_score = 0.90
    c_aapl_p2 = _make_synthetic_chunk("a-2", "AAPL", 2025, 11, "Apple part 2.", table_group="tg-a", table_part=2)
    c_aapl_p2.filing_id = c_aapl.filing_id
    c_msft.relevance_score = 0.85

    async def _ret(sq: SubQuery, _sc: AccessScope) -> list[Chunk]:
        return [c_aapl] if sq.ticker == "AAPL" else [c_msft]

    async def _exp(chs: list[Chunk], _sc: AccessScope) -> list[Chunk]:
        return [c_aapl, c_aapl_p2] if chs[0].company_ticker == "AAPL" else list(chs)

    seen_final: list[tuple[str, float | None]] = []

    async def _tok(_a: int, _q: str, ch: list[Chunk]) -> AsyncIterator[str]:
        seen_final.extend((c.id, c.relevance_score) for c in ch)
        yield "Apple and Microsoft metrics were $100 million in fiscal 2025 [P1]."

    async def _ok_claim(_s: str, _p: list[str]):
        from app.grounding.stream_validator import ClaimSupportResult

        return ClaimSupportResult(supported=True, claim_check_ms=1.0)

    _ = [
        ev
        async for ev in run_chat_graph(
            "Compare AAPL and MSFT in FY2025.",
            scope=scope,
            retriever=_ret,
            table_expander=_exp,
            token_stream_factory=_tok,
            claim_verifier=_ok_claim,
        )
    ]
    assert [cid for cid, _ in seen_final] == ["a-1", "a-2", "m-1"]
    assert seen_final[1][1] == pytest.approx(0.90 - 1e-6)


@pytest.mark.asyncio
async def test_answer_cache_keys_and_semantic_gray_zone_characterization() -> None:
    """Pin build_cache_key hash matrix and lookup_semantic shortlist/equiv gates."""
    from datetime import UTC, datetime

    from app.cache.answer_cache import (
        AnswerCacheService,
        CachedSentence,
        build_cache_key,
        reset_cache_metrics,
    )
    from app.db.models import AnswerCache
    from app.graph.nodes.analyze import analyze_question

    s_aapl = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    s_both = AccessScope(user_id=uuid.uuid4(), role="partner", allowed_tickers=frozenset())
    matrix = [
        build_cache_key(
            scope=s_aapl,
            question="  What was Apple revenue in FY2025? ",
            resolved_companies=("AAPL",),
            resolved_fiscal_years=(2025,),
            resolved_filing_types=("10-K",),
            index_version="idx_v3",
            prompt_version="v3",
            model_version="m1",
        ),
        build_cache_key(
            scope=s_aapl,
            question="what was apple revenue in fy2025?",
            resolved_companies=("AAPL",),
            resolved_fiscal_years=(2025,),
            resolved_filing_types=("10-K",),
            index_version="idx_v3",
            prompt_version="v3",
            model_version="m1",
        ),
        build_cache_key(
            scope=s_both,
            question="what was apple revenue in fy2025?",
            resolved_companies=("AAPL",),
            resolved_fiscal_years=(2025,),
            resolved_filing_types=(),
            index_version="idx_v3",
            prompt_version="v3",
            model_version="m1",
        ),
    ]
    assert matrix[0] == matrix[1] != matrix[2]
    assert _sha16(json.dumps(matrix)) == "abae1afb44d0cbd0"

    def _entry(key: str, q_text: str) -> AnswerCache:
        blob = json.dumps(
            [
                dataclasses.asdict(
                    CachedSentence(
                        text=f"Answer for {key}",
                        citations=[
                            {
                                "chunk_id": "c1",
                                "company": "AAPL",
                                "form": "10-K",
                                "fiscal_year": 2025,
                                "printed_page": 1,
                                "source_url": "https://sec.gov/x",
                                "label": "AAPL 10-K",
                            }
                        ],
                    )
                )
            ]
        )
        return AnswerCache(
            id=uuid.uuid4(),
            cache_key=key,
            coverage_hash=s_aapl.coverage_hash(),
            resolved_companies=["AAPL"],
            resolved_fiscal_years=[2025],
            resolved_filing_types=["10-K"],
            question_text=q_text,
            answer_text=blob,
            index_version="idx_v3",
            prompt_version="v3",
            model_version="m1",
            hit_count=0,
            is_valid=True,
            created_at=datetime.now(UTC),
        )

    class _FakeSemSession:
        def __init__(self, rows: list[tuple[AnswerCache, float]]) -> None:
            self.rows = rows

        async def execute(self, stmt: Any) -> MagicMock:
            sql_text = str(stmt)
            res = MagicMock()
            if sql_text.lstrip().upper().startswith("UPDATE"):
                return res
            res.all.return_value = list(self.rows)
            return res

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    analyzed = analyze_question("What was AAPL sales in FY2025?", scope=s_aapl)
    svc = AnswerCacheService(
        semantic_enabled=True,
        equiv_enabled=True,
        semantic_threshold=0.90,
        candidate_threshold=0.72,
        index_version="idx_v3",
        prompt_version="v3",
        model_version="m1",
    )

    # Gray zone: first shortlist candidate (0.84) rejected -> second (0.79) accepted.
    equiv_log: list[str] = []

    async def _equiv(_in_q: str, cached_q: str) -> bool:
        equiv_log.append(cached_q)
        return "match" in cached_q

    hit_gray = await svc.lookup_semantic(
        scope=s_aapl,
        analyzed=analyzed,
        query_embedding=[0.1] * 4,
        session=_FakeSemSession([(_entry("k-miss", "wrong question"), 0.16), (_entry("k-hit", "match question"), 0.21)]),  # type: ignore[arg-type]
        equivalence_checker=_equiv,
    )
    assert hit_gray is not None and hit_gray.cache_key == "k-hit"
    assert equiv_log == ["wrong question", "match question"]

    # Direct hit (>= 0.90) skips equiv gate; below floor (< 0.72) misses without equiv call.
    reset_cache_metrics()
    equiv_calls_direct: list[str] = []

    async def _record_equiv(_a: str, b: str) -> bool:
        equiv_calls_direct.append(b)
        return False

    hit_direct = await svc.lookup_semantic(
        scope=s_aapl,
        analyzed=analyzed,
        query_embedding=[0.1] * 4,
        session=_FakeSemSession([(_entry("k-dir", "direct"), 0.08)]),  # type: ignore[arg-type]
        equivalence_checker=_record_equiv,
    )
    miss_low = await svc.lookup_semantic(
        scope=s_aapl,
        analyzed=analyzed,
        query_embedding=[0.1] * 4,
        session=_FakeSemSession([(_entry("k-low", "low"), 0.30)]),  # type: ignore[arg-type]
        equivalence_checker=_record_equiv,
    )
    assert hit_direct is not None and hit_direct.cache_key == "k-dir"
    assert miss_low is None
    assert equiv_calls_direct == []


@pytest.mark.asyncio
async def test_chat_route_exact_bypass_and_retriever_modes_characterization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin exhausted-cap exact-cache bypass on /chat/stream and retriever dual session parity."""
    from datetime import UTC, datetime

    import httpx

    import app.api.routes.chat as chat_mod
    import app.graph.graph as graph_mod
    from app.auth.service import get_current_scope
    from app.cache.answer_cache import AnswerCacheService, CachedSentence
    from app.core.config import settings
    from app.db.engine import get_db, get_read_db
    from app.db.models import AuditLog, Message, Thread
    from app.graph.nodes.analyze import analyze_question
    from app.main import create_app
    from app.resilience.rate_limit import (
        DailySpendLimiter,
        GlobalConcurrencyGuard,
        SlidingWindowRateLimiter,
        get_concurrency_guard,
        get_daily_spend_limiter,
        get_rate_limiter,
    )
    from app.resilience.redis_client import RedisUnavailableError
    from app.safety.bulk_extraction import BulkExtractionDetector, get_bulk_detector

    kv_store: dict[str, str] = {}
    sets_store: dict[str, set[str]] = {}

    class _MemRedisClient:
        def __init__(self, _url: str = "", **_kw: Any) -> None:
            pass

        async def command(self, *parts: str | float) -> Any:
            cmd = str(parts[0]).upper()
            if cmd == "GET":
                return kv_store.get(str(parts[1]))
            if cmd == "PING":
                return "PONG"
            return "OK"

        async def pipeline(self, cmds: list[tuple[str | float, ...]]) -> list[Any]:
            out: list[Any] = []
            for parts in cmds:
                cmd = str(parts[0]).upper()
                if cmd == "SET":
                    kv_store[str(parts[1])] = str(parts[2])
                    out.append("OK")
                elif cmd == "SADD":
                    s = sets_store.setdefault(str(parts[1]), set())
                    added = sum(1 for m in parts[2:] if str(m) not in s and not s.add(str(m)))
                    out.append(added)
                else:
                    out.append(1)
            return out

    monkeypatch.setattr(settings, "REDIS_URL", "redis://mem/0")
    monkeypatch.setattr(chat_mod, "AsyncRedisClient", _MemRedisClient)
    score_calls: list[tuple[str, float]] = []
    trace_calls: list[str] = []

    async def _fake_trace(*_a: Any, **kw: Any) -> str:
        trace_calls.append(str(kw.get("trace_name", "t")))
        return "trace-char-1"

    async def _fake_score(_tid: str, name: str, val: float, **_kw: Any) -> bool:
        score_calls.append((name, val))
        return True

    monkeypatch.setattr(graph_mod, "record_langfuse_trace", _fake_trace)
    monkeypatch.setattr(chat_mod, "attach_score", _fake_score)

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    mem_redis = _MemRedisClient()
    cache_svc = AnswerCacheService(redis_client=mem_redis, semantic_enabled=False)  # type: ignore[arg-type]
    cached_q = "What was AAPL revenue in FY2025?"
    await cache_svc.store(
        scope=scope,
        analyzed=analyze_question(cached_q, scope=scope),
        sentences=[
            CachedSentence(
                text="AAPL revenue was $100 million in fiscal 2025 [P1].",
                citations=[
                    {
                        "chunk_id": "c1",
                        "company": "AAPL",
                        "form": "10-K",
                        "fiscal_year": 2025,
                        "printed_page": 10,
                        "source_url": "https://sec.gov/x",
                        "label": "Apple, 10-K, FY2025, p. 10",
                    }
                ],
            )
        ],
    )

    class _MiniSession:
        def __init__(self) -> None:
            self.threads: dict[uuid.UUID, Thread] = {}
            self.messages: list[Message] = []
            self.audit_logs: list[AuditLog] = []

        def add(self, obj: Any) -> None:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if isinstance(obj, Thread):
                self.threads[obj.id] = obj
            elif isinstance(obj, Message):
                obj.created_at = getattr(obj, "created_at", None) or datetime.now(UTC)
                self.messages.append(obj)
            elif isinstance(obj, AuditLog):
                self.audit_logs.append(obj)

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def execute(self, _stmt: Any) -> MagicMock:
            res = MagicMock()
            res.all.return_value = []
            res.scalar_one_or_none.return_value = None
            return res

    session = _MiniSession()
    spend_limiter = DailySpendLimiter(cap_usd=0.05, redis_client=None)
    await spend_limiter.record_spend(0.05)

    app = create_app()

    async def _db_override():
        yield session

    app.dependency_overrides[get_current_scope] = lambda: scope
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_read_db] = _db_override
    app.dependency_overrides[get_rate_limiter] = lambda: SlidingWindowRateLimiter(rpm=100, daily_budget=1000, redis_client=None)
    app.dependency_overrides[get_daily_spend_limiter] = lambda: spend_limiter
    app.dependency_overrides[get_concurrency_guard] = lambda: GlobalConcurrencyGuard(max_concurrent=5)
    app.dependency_overrides[get_bulk_detector] = lambda: BulkExtractionDetector(max_requests=50)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        hit_resp = await client.post("/chat/stream", json={"question": cached_q})
        miss_resp = await client.post("/chat/stream", json={"question": "What was AAPL margin in FY2025?"})

    assert hit_resp.status_code == 200
    assert "x-thread-id" in hit_resp.headers
    assert '"cached":true' in hit_resp.text.lower()
    assert len(score_calls) == 4 and len(trace_calls) == 1
    assert miss_resp.status_code == 429 and "Retry-After" in miss_resp.headers
    assert RedisUnavailableError is not None

    # build_production_retriever produces identical chunk IDs on factory vs locked-session paths.
    c_vec = _make_synthetic_chunk("ret-v1", "AAPL", 2025, 10, "Vector")
    c_fts = _make_synthetic_chunk("ret-f1", "AAPL", 2025, 12, "Keyword")

    class _DummyEmbed:
        async def embed_query(self, _q: str, **_kw: object) -> list[float]:
            return [0.1, 0.2]

    monkeypatch.setattr(chat_mod, "vector_search_chunks", AsyncMock(return_value=[c_vec]))
    monkeypatch.setattr(chat_mod, "full_text_search_chunks", AsyncMock(return_value=[c_fts]))

    class _Ctx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_a: object) -> None:
            return None

    sq = SubQuery(ticker="AAPL", fiscal_year=2025, query_text=cached_q)
    r_lock = chat_mod.build_production_retriever(object(), question=cached_q, embedder=_DummyEmbed(), expand_tables=False)  # type: ignore[arg-type]
    r_fac = chat_mod.build_production_retriever(None, question=cached_q, embedder=_DummyEmbed(), expand_tables=False, read_session_factory=lambda: _Ctx())  # type: ignore[arg-type,return-value]
    assert [c.id for c in await r_lock(sq, scope)] == [c.id for c in await r_fac(sq, scope)]


@pytest.mark.asyncio
async def test_synthetic_replay_eval_and_fenced_judge_characterization(tmp_path: Path) -> None:
    """Pin hermetic replay_eval_results over sidecar chunks and markdown-fenced judge JSON parsing."""
    import httpx

    from evals.judge import evaluate_item_with_judge
    from evals.run import _chunk_text_sha256

    c1_dict = {
        "id": "syn-rep-1",
        "company_ticker": "AAPL",
        "fiscal_year": 2025,
        "printed_page": 23,
        "section": "Item 7",
        "accession": "0000320193-25-000079",
        "form": "10-K",
        "kind": "text",
        "header": "AAPL | 10-K | FY2025 | Item 7",
        "text": "Synthetic net sales were $209,586 million in fiscal 2025 and $201,183 million in fiscal 2024 (4% growth).",
        "metadata": {"form": "10-K", "accession": "0000320193-25-000079"},
    }
    sidecar = tmp_path / "replay_cache" / "syn_chunks.json"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(json.dumps({"G01": [c1_dict]}), encoding="utf-8")

    clean_sent = "Synthetic net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in fiscal 2024."
    raw_sent = f"{clean_sent[:-1]} [P1]."
    replay_file = tmp_path / "syn.json"
    replay_file.write_text(
        json.dumps(
            {
                "replay_payload_file": "replay_cache/syn_chunks.json",
                "questions": [
                    {
                        "id": "G01",
                        "split": "dev",
                        "type": "number_lookup",
                        "risk": "high",
                        "status": "evaluable",
                        "replay_chunk_refs": [{"chunk_id": "syn-rep-1", "sha256": _chunk_text_sha256(c1_dict)}],
                        "raw_generations": [raw_sent],
                        # stream_validator strips '[P1]' without collapsing the pre-period space before claim_verifier.
                        "claim_verifier_outputs": [{"sentence": f"{clean_sent[:-1]} .", "supported": True, "claim_check_ms": 1.0}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    replayed, summ, *_ = await replay_eval_results(replay_file, dataset="golden_v1", ids={"G01"})
    assert len(replayed) == 1
    r0 = replayed[0]
    assert (r0.question_id, r0.numeric_grounding, r0.is_idk, r0.withheld, _sha12(r0.answer)) == (
        "G01",
        True,
        False,
        False,
        _sha12("Synthetic net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in fiscal 2024."),
    )
    assert dataclasses.asdict(summ["dev"])["numeric_grounding_pass_count"] == 1

    def _fenced_judge(_req: httpx.Request) -> httpx.Response:
        fenced = (
            "```json\n"
            + json.dumps(
                {
                    "supported": True,
                    "relevancy_score": 0.95,
                    "quoted_evidence": "Synthetic revenue was $200 million.",
                    "reason": "exact figure",
                }
            )
            + "\n```"
        )
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": fenced}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_fenced_judge)) as j_client:
        j_res = await evaluate_item_with_judge(
            item_id="SYN-J1",
            question="What was revenue?",
            passages=["AAPL FY2025: Synthetic revenue was $200 million."],
            answer="Revenue was $200 million.",
            judge_model="judge-distinct-model",
            http_client=j_client,
        )
    assert (j_res.raw_supported, j_res.quote_verified, j_res.effective_supported, j_res.relevancy_score) == (
        True,
        True,
        True,
        pytest.approx(0.95),
    )


@pytest.mark.asyncio
async def test_http_client_forwarding_and_eval_embed_dedup_characterization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin shared httpx client forwarding across graph/chat/eval and eval embed deduplication."""
    import httpx

    import app.api.routes.chat as chat_mod
    import app.graph.graph as graph_mod
    import evals.run as eval_run_mod
    from app.api.schemas import CitationPayload, DoneEvent, SentenceEvent
    from app.core.config import settings
    from app.retrieval.rerank import RerankOutcome

    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )
    c24 = _make_synthetic_chunk(
        "SYN-S4-24",
        "AAPL",
        2024,
        9,
        "Apple revenue was $90 million in FY2024 and $100 million outlook for FY2025.",
    )
    c25 = _make_synthetic_chunk(
        "SYN-S4-25",
        "AAPL",
        2025,
        10,
        "Apple revenue was $100 million in FY2025.",
    )

    # (a) run_chat_graph forwards injected http_client to record_langfuse_trace.
    trace_clients: list[Any] = []

    async def _fake_trace(*_args: Any, **kwargs: Any) -> str:
        trace_clients.append(kwargs.get("http_client"))
        return "trace-step4"

    monkeypatch.setattr(graph_mod, "record_langfuse_trace", _fake_trace)

    async def _tokens_a(_attempt: int, _q: str, _ch: list[Chunk]) -> AsyncIterator[str]:
        yield "Apple revenue was $100 million in FY2025 [P1]."

    async def _verified_a(_sent: str, _passages: list[str]) -> SimpleNamespace:
        return SimpleNamespace(supported=True, reason="ok", claim_check_ms=1.0)

    async with httpx.AsyncClient() as sentinel_client:
        evs_a = [
            ev
            async for ev in run_chat_graph(
                "What was AAPL revenue in FY2025?",
                scope=scope,
                retriever=AsyncMock(return_value=[c25]),
                token_stream_factory=_tokens_a,
                claim_verifier=_verified_a,
                override_plan=[
                    SubQuery(
                        ticker="AAPL",
                        fiscal_year=2025,
                        query_text="revenue",
                    )
                ],
                record_trace=True,
                http_client=sentinel_client,
            )
        ]
    assert any(isinstance(e, SentenceEvent) for e in evs_a)
    assert trace_clients == [sentinel_client]

    # (b) _persist_assistant_turn shares one AsyncClient across attach_score + online judge and closes it.
    score_clients: list[Any] = []
    judge_clients: list[Any] = []

    async def _fake_attach(
        _tid: str,
        _name: str,
        _val: float,
        *,
        is_public_data: bool = True,
        http_client: httpx.AsyncClient | None = None,
    ) -> bool:
        assert is_public_data is True
        score_clients.append(http_client)
        return True

    async def _fake_online_judge(**kwargs: Any) -> bool:
        judge_clients.append(kwargs.get("http_client"))
        return True

    monkeypatch.setattr(chat_mod, "attach_score", _fake_attach)
    monkeypatch.setattr(chat_mod, "should_sample_online_judge", lambda _tid: True)
    monkeypatch.setattr(chat_mod, "maybe_run_online_judge_sample", _fake_online_judge)
    monkeypatch.setattr(chat_mod, "check_online_score_alert", lambda *_a, **_k: None)

    fake_session = MagicMock()
    fake_session.flush = AsyncMock()
    fake_session.execute = AsyncMock()
    fake_session.commit = AsyncMock()
    cit = CitationPayload(
        chunk_id="SYN-S4-25",
        company="AAPL",
        form="10-K",
        fiscal_year=2025,
        printed_page=10,
        source_url="https://example.invalid/aapl-2025",
        label="AAPL 10-K FY2025 p.10",
    )
    await chat_mod._persist_assistant_turn(
        fake_session,
        scope=scope,
        thread_id=uuid.uuid4(),
        question_text="What was Apple revenue?",
        emitted=[
            SentenceEvent(text="Apple revenue was $100 million in FY2025.", citations=[cit]),
            DoneEvent(mode="normal", trace_id="trace-step4"),
        ],
        sentences=["Apple revenue was $100 million in FY2025."],
        citations=[{"quote_span": "Apple revenue was $100 million in FY2025."}],
        last_notice=None,
        done_mode="normal",
        trace_id="trace-step4",
        fallback_text=None,
        validation_traces=[],
        retrieval_traces=[],
    )
    assert len(score_clients) >= 1 and len(judge_clients) == 1
    shared_turn_client = score_clients[0]
    assert isinstance(shared_turn_client, httpx.AsyncClient)
    assert all(c is shared_turn_client for c in score_clients)
    assert judge_clients[0] is shared_turn_client
    assert shared_turn_client.is_closed is True

    # (c) _evaluate_graph_question shares one AsyncClient across stages and deduplicates embed_query.
    embed_calls: list[tuple[str, Any]] = []
    rewrite_clients: list[Any] = []
    rerank_clients: list[Any] = []
    gen_clients: list[Any] = []
    claim_clients: list[Any] = []
    judge_eval_clients: list[Any] = []

    class _FakeEvalEmbedder:
        def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
            self.http_client = http_client

        async def embed_query(self, query: str, *, is_public_data: bool) -> list[float]:
            assert is_public_data is True
            embed_calls.append((query, self.http_client))
            return [0.25, 0.75]

    async def _fake_vector_search(
        _session: Any,
        _q: str,
        _sc: AccessScope,
        *,
        is_public_data: bool = True,
        query_embedding: list[float] | None = None,
        embedding_client: Any = None,
        limit: int = 10,
        fiscal_year: int | None = None,
    ) -> list[Chunk]:
        assert is_public_data is True and query_embedding == [0.25, 0.75]
        return [c24] if fiscal_year == 2024 else [c25]

    async def _fake_fts(*_a: Any, **_kw: Any) -> list[Chunk]:
        return []

    async def _fake_expand(_s: Any, ch: list[Chunk], *, scope: AccessScope | None = None) -> list[Chunk]:
        return list(ch)

    async def _fake_focus(
        _q: str,
        sqs: list[SubQuery],
        *,
        is_public_data: bool = True,
        on_usage: Any = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> list[SubQuery]:
        rewrite_clients.append(http_client)
        return list(sqs)

    async def _fake_rerank(
        _q: str,
        ch: list[Chunk],
        _sc: AccessScope,
        *,
        top_n: int = 10,
        is_public_data: bool = True,
        client: httpx.AsyncClient | None = None,
    ) -> RerankOutcome:
        rerank_clients.append(client)
        return RerankOutcome(chunks=list(ch[:top_n]), latency_ms=1.0, fallback_used=False, metadata={"spend_usd": 0.0})

    async def _fake_stream(
        _q: str,
        _ch: list[Chunk],
        *,
        http_client: httpx.AsyncClient | None = None,
        **_kw: Any,
    ) -> AsyncIterator[str]:
        gen_clients.append(http_client)
        yield "Apple revenue was $100 million [P1][P2]."

    async def _fake_claim(
        _sent: str,
        _passages: list[str],
        *,
        http_client: httpx.AsyncClient | None = None,
        **_kw: Any,
    ) -> SimpleNamespace:
        claim_clients.append(http_client)
        return SimpleNamespace(supported=True, reason="ok", claim_check_ms=1.0)

    async def _fake_eval_judge(
        *,
        http_client: httpx.AsyncClient | None = None,
        **_kw: Any,
    ) -> SimpleNamespace:
        judge_eval_clients.append(http_client)
        return SimpleNamespace(
            judge_supported=True,
            reason="ok",
            quoted_evidence="Apple revenue was $100 million in FY2025.",
            relevancy_score=0.95,
            effective_supported=True,
            prompt_tokens=10,
            completion_tokens=5,
        )

    monkeypatch.setattr(settings, "RERANK_PER_SUBQUERY_ENABLED", True)
    monkeypatch.setattr(eval_run_mod, "GuardedOpenAIEmbeddings", _FakeEvalEmbedder)
    monkeypatch.setattr(chat_mod, "vector_search_chunks", _fake_vector_search)
    monkeypatch.setattr(chat_mod, "full_text_search_chunks", _fake_fts)
    monkeypatch.setattr(eval_run_mod, "expand_table_parts", _fake_expand)
    monkeypatch.setattr(eval_run_mod, "focus_subqueries", _fake_focus)
    monkeypatch.setattr(eval_run_mod, "rerank_chunks_with_fallback", _fake_rerank)
    monkeypatch.setattr(eval_run_mod, "stream_grounded_tokens", _fake_stream)
    monkeypatch.setattr(eval_run_mod, "verify_claim_support", _fake_claim)
    monkeypatch.setattr(eval_run_mod, "evaluate_item_with_judge", _fake_eval_judge)

    res = await eval_run_mod._evaluate_graph_question(
        q={
            "id": "SYN-STEP4",
            "split": "dev",
            "type": "comparison",
            "question": "Compare AAPL revenue in FY2024 and FY2025.",
            "evidence": [
                {"filing": "AAPL 10-K FY2024", "accession": "0000000000-24-000001", "printed_page": 9},
                {"filing": "AAPL 10-K FY2025", "accession": "0000000000-25-000001", "printed_page": 10},
            ],
            "answer_facts": [{"value": "100 million"}],
        },
        scope=scope,
        session=object(),
        ingested_filings={"AAPL 10-K FY2024", "AAPL 10-K FY2025"},
        required_filings=["AAPL 10-K FY2024", "AAPL 10-K FY2025"],
        gold_pages_per_filing={"AAPL 10-K FY2024": [9], "AAPL 10-K FY2025": [10]},
        mode="full",
        model="gpt-mock",
        prompt_version="v3",
        cache_service=None,
        bypass_cache=True,
        run_judge=True,
        spend_tracker=None,
        rerank_top_n=5,
    )
    assert res.judge_supported is True
    assert len(embed_calls) == 1
    assert len(rewrite_clients) == 1
    assert len(rerank_clients) >= 1
    assert len(gen_clients) >= 1
    assert len(claim_clients) >= 1
    assert len(judge_eval_clients) == 1
    eval_client = embed_calls[0][1]
    assert isinstance(eval_client, httpx.AsyncClient)
    all_eval_clients = (
        rewrite_clients + rerank_clients + gen_clients + claim_clients + judge_eval_clients
    )
    assert all(c is eval_client for c in all_eval_clients)
    assert eval_client.is_closed is True


@pytest.mark.asyncio
async def test_spend_tracker_cost_helpers_and_direct_eval_characterization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin Step 5 SpendTracker rate helpers and _evaluate_direct_question cost/grounding parity."""
    import evals.run as eval_run_mod
    from app.grounding.numbers import verify_numbers_grounded, verify_table_number_units
    from evals.judge import SpendTracker

    assert SpendTracker.cost_for_tokens("gpt-5.4-nano-2026-03-17", 1_000_000, 1_000_000) == pytest.approx(1.45)
    assert SpendTracker.cost_for_tokens("gpt-5.4-mini-2026-03-17", 1_000_000, 1_000_000) == pytest.approx(5.25)
    assert SpendTracker.cost_for_tokens("unknown-model", 1_000_000, 1_000_000) == pytest.approx(25.0)
    assert SpendTracker.estimate_input_cost("gpt-5.4-nano", 400) == pytest.approx(250 / 1_000_000.0 * 0.20)
    assert SpendTracker.estimate_input_cost("gpt-5.4-nano", 4000) == pytest.approx(1000 / 1_000_000.0 * 0.20)

    c25 = _make_synthetic_chunk("SYN-S5-1", "AAPL", 2025, 10, "Apple revenue was $100 million in FY2025.")
    c25.distance = 0.12  # type: ignore[attr-defined]

    async def _fake_vec(*_a: Any, **_kw: Any) -> list[Chunk]:
        return [c25]

    async def _fake_gen(*_a: Any, **_kw: Any) -> SimpleNamespace:
        ans = "Apple revenue was $100 million."
        return SimpleNamespace(
            answer=ans,
            citations=["AAPL, 2025 Form 10-K, page 10 (Item 7)"],
            number_check=verify_numbers_grounded(ans, [c25.text], cited_chunks=[c25]),
            table_unit_check=verify_table_number_units(ans, []),
            finish_reason="stop",
            usage={"prompt_tokens": 1_000_000, "completion_tokens": 100_000, "total_tokens": 1_100_000},
        )

    monkeypatch.setattr(eval_run_mod, "vector_search_chunks", _fake_vec)
    monkeypatch.setattr(eval_run_mod, "generate_grounded_answer", _fake_gen)

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    res = await eval_run_mod._evaluate_direct_question(
        q={
            "id": "SYN-S5-DIRECT",
            "split": "dev",
            "type": "number_lookup",
            "question": "What was AAPL revenue in FY2025?",
            "evidence": [{"filing": "AAPL 10-K FY2025", "accession": "0000000000-25-000001", "printed_page": 10}],
            "answer_facts": [{"value": "100 million"}],
        },
        scope=scope,
        session=object(),
        ingested_filings={"AAPL 10-K FY2025"},
        required_filings=["AAPL 10-K FY2025"],
        gold_pages_per_filing={"AAPL 10-K FY2025": [10]},
        mode="full",
        model="gpt-mock",
        query_vector=[0.1, 0.2],
        retrieval_method="vector",
        prompt_version="v3",
        cache_service=None,
        bypass_cache=True,
    )
    assert res.status == "evaluable"
    assert res.cosine_distances == [pytest.approx(0.12)]
    assert res.numeric_exactness == 1.0
    assert res.correctness == 1.0
    # Pinned to gpt-5.4-mini rates (0.75/1M + 0.1*4.50/1M = 1.20) even with model="gpt-mock".
    assert res.cost_usd == pytest.approx(1.20)


def test_numbers_computed_clauses_scale_precedence_and_decline_characterization() -> None:
    """Pin uncovered numbers.py branches: abs_diff/sum/neg RHS/pct tol, header precedence, prose YoY decline."""
    from app.grounding.numbers import extract_scale_map, extract_scaled_passage_values

    passage = "[P1] (page 12)\nRevenue was $100 million and $250 million; prior baseline $120 million and $50 million."
    # abs_diff, sum, negative RHS, and decimal pct boundary (|20.00 - 20.00| <= 0.005001).
    ok_res = verify_numbers_grounded(
        "Delta (computed: |100 - 250| = 150), sum (computed: 100 + 250 = 350), "
        "drop (computed: 100 - 250 = -150), pct (computed: (120 - 100) / 100 = 20.00%).",
        [passage],
    )
    assert ok_res.is_verified is True
    assert len(ok_res.calculated_numbers) == 4

    # Out-of-tolerance pct (20.01% vs 20.005001% ceiling), wrong pct denominator, and page-number operand.
    bad_tol = verify_numbers_grounded("Pct (computed: (120 - 100) / 100 = 20.01%).", [passage])
    bad_den = verify_numbers_grounded("Pct (computed: (120 - 100) / 50 = 40%).", [passage])
    bad_page = verify_numbers_grounded("Diff (computed: 100 - 12 = 88).", [passage])
    assert (bad_tol.is_verified, bad_den.is_verified, bad_page.is_verified) == (False, False, False)

    # First-match header precedence differs intentionally between extract_scaled_passage_values and extract_scale_map.
    assert extract_scaled_passage_values(["(in thousands) (in billions)\n10"]) == [10_000.0]
    assert extract_scale_map(["(in thousands) (in billions)\n$1,000"]) == {"1000": {"billion"}}

    # Multi-scaled-number answer resolved via extract_scaled_passage_values.
    scaled_ans = verify_numbers_grounded(
        "Revenue was $383.3 billion while capex was $1.25 million.",
        ["Revenue was $383,285 million and capex was $1,250 thousand."],
    )
    assert scaled_ans.is_verified is True

    # Prose inline-scale entries + decreasing YoY negative percent formula branch.
    c24 = _make_synthetic_chunk("SYN-N24", "AMZN", 2024, 5, "Amazon net sales totaled $600 billion.")
    c25 = _make_synthetic_chunk("SYN-N25", "AMZN", 2025, 6, "Amazon net sales totaled $540 billion.")
    facts = compute_facts_for_passages([c24, c25])
    assert len(facts) == 1
    assert facts[0].pct_change_str == "-10.0%"
    assert "(computed: (540 - 600) / 600 = -10.0%)" in facts[0].pct_formula


def test_numbers_lazy_extract_scaled_passage_values_call_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm extract_scaled_passage_values runs 0x unless scaled fallback needed, and at most 1x per call."""
    import app.grounding.numbers as numbers_mod

    orig_extract = numbers_mod.extract_scaled_passage_values
    calls = 0

    def _spy_extract(passages: list[str]) -> list[float]:
        nonlocal calls
        calls += 1
        return orig_extract(passages)

    monkeypatch.setattr(numbers_mod, "extract_scaled_passage_values", _spy_extract)

    # Literal match and unscaled unverified number never invoke extract_scaled_passage_values.
    assert verify_numbers_grounded("Revenue was $100 million.", ["Revenue was $100 million."]).is_verified is True
    assert verify_numbers_grounded("Revenue was $999.", ["Revenue was $100 million."]).is_verified is False
    assert calls == 0

    # Two scaled numbers in one answer call extract_scaled_passage_values at most once.
    res_multi = verify_numbers_grounded(
        "Revenue was $383.3 billion while capex was $1.25 million.",
        ["Revenue was $383,285 million and capex was $1,250 thousand."],
    )
    assert res_multi.is_verified is True
    assert calls == 1


@pytest.mark.asyncio
async def test_stream_validator_notice_payloads_and_flush_tail_characterization() -> None:
    """Pin withheld vs guardrail_down notice metadata fields and flush-tail routing."""
    from app.grounding.stream_validator import stream_validated_sentences
    from app.safety.scope_check import BLOCK_MESSAGES

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    chunk = _make_synthetic_chunk("SYN-SV1", "AAPL", 2025, 10, "Revenue was $100 million in fiscal 2025.")

    async def _gen(parts: list[str]) -> AsyncIterator[str]:
        for p in parts:
            yield p

    async def _down(_sent: str, _passages: list[str]) -> Any:
        raise RuntimeError("verifier down")

    down_evs = [
        e
        async for e in stream_validated_sentences(
            lambda _a: _gen(["Revenue was $100 million [P1]."]),
            [chunk],
            scope=scope,
            claim_verifier=_down,
        )
    ]
    assert [e.type for e in down_evs] == ["notice", "done"]
    assert (down_evs[0].notice_kind, down_evs[0].failure_reason, down_evs[0].withheld, down_evs[0].retried) == (
        "guardrail_down",
        "claim_verifier_down",
        True,
        False,
    )
    assert down_evs[0].text == BLOCK_MESSAGES["guardrail_down"]

    # Unterminated flush tail fails with withheld notice and preserves full generated_text + grounded_figures.
    withheld_evs = [
        e
        async for e in stream_validated_sentences(
            lambda _a: _gen(["Revenue was $100 million and $999 million [P1]"]),
            [chunk],
            scope=scope,
        )
    ]
    assert [e.type for e in withheld_evs] == ["notice", "done"]
    assert (withheld_evs[0].notice_kind, withheld_evs[0].failure_reason, withheld_evs[0].retried) == (
        "withheld",
        "ungrounded_number",
        True,
    )
    assert withheld_evs[0].unverified_numbers == ["$999"]
    assert withheld_evs[0].withheld_sentence == "Revenue was $100 million and $999 million [P1]"
    assert withheld_evs[0].generated_text == "Revenue was $100 million and $999 million [P1]"


@pytest.mark.asyncio
async def test_answer_cache_semantic_error_rollback_and_store_upsert_characterization() -> None:
    """Pin lookup_semantic rollback/hit-count error paths and store existing-row upsert + PG rollback."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.exc import SQLAlchemyError

    from app.cache.answer_cache import AnswerCacheService, CachedSentence
    from app.db.models import AnswerCache
    from app.graph.nodes.analyze import analyze_question

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    analyzed = analyze_question("What was Apple net sales in FY2025?", scope=scope)
    svc = AnswerCacheService(
        redis_client=None,
        semantic_enabled=True,
        semantic_threshold=0.90,
        candidate_threshold=0.72,
        record_global_metrics=False,
    )

    class _RollbackReadSession:
        def __init__(self, *, fail_select: bool = False, row: AnswerCache | None = None) -> None:
            self.fail_select = fail_select
            self.row = row
            self.rollbacks = 0

        async def execute(self, stmt: Any) -> Any:
            if self.fail_select:
                raise SQLAlchemyError("read down")
            res = MagicMock()
            res.all.return_value = [(self.row, 0.02)] if self.row is not None else []
            return res

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            self.rollbacks += 1

    class _FailUpdateSession:
        def __init__(self) -> None:
            self.rollbacks = 0

        async def execute(self, _stmt: Any) -> Any:
            raise SQLAlchemyError("write lock timeout")

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            self.rollbacks += 1

    # Missing session/embedding records semantic_misses without touching DB.
    assert await svc.lookup_semantic(scope=scope, analyzed=analyzed, session=None, query_embedding=[0.1] * 4) is None
    assert await svc.lookup_semantic(scope=scope, analyzed=analyzed, session=_RollbackReadSession(), query_embedding=None) is None  # type: ignore[arg-type]
    assert svc.stats.semantic_misses == 2

    # Select failure rolls back read session and increments semantic_errors + semantic_misses.
    err_read = _RollbackReadSession(fail_select=True)
    assert (
        await svc.lookup_semantic(
            scope=scope,
            analyzed=analyzed,
            session=err_read,  # type: ignore[arg-type]
            query_embedding=[0.1] * 4,
        )
        is None
    )
    assert err_read.rollbacks == 1
    assert svc.stats.semantic_errors == 1
    assert svc.stats.semantic_misses == 3

    # hit_count update failure rolls back write_session but still serves the cached answer.
    existing = AnswerCache(
        id=uuid.uuid4(),
        cache_key=svc.key_for(scope, analyzed),
        coverage_hash=scope.coverage_hash(),
        resolved_companies=["AAPL"],
        resolved_fiscal_years=[2025],
        resolved_filing_types=[],
        question_text="original question text",
        question_embedding=[0.1] * 4,
        answer_text=json.dumps([{"text": "Revenue was $100 million.", "citations": []}]),
        citations=[],
        index_version=svc.index_version,
        prompt_version=svc.prompt_version,
        model_version=svc.model_version,
        hit_count=4,
        is_valid=True,
        created_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    fail_write = _FailUpdateSession()
    hit = await svc.lookup_semantic(
        scope=scope,
        analyzed=analyzed,
        query_embedding=[0.1] * 4,
        session=_RollbackReadSession(row=existing),  # type: ignore[arg-type]
        write_session=fail_write,  # type: ignore[arg-type]
    )
    assert hit is not None and hit.cache_key == existing.cache_key
    assert fail_write.rollbacks == 1
    assert svc.stats.semantic_errors == 2
    assert svc.stats.semantic_hits == 1

    # Store with pre-existing cache_key updates fields in place and resets hit_count/is_valid.
    class _UpsertSession:
        def __init__(self, row: AnswerCache | None, *, fail_commit: bool = False) -> None:
            self.row = row
            self.fail_commit = fail_commit
            self.added: list[Any] = []
            self.commits = 0
            self.rollbacks = 0

        def add(self, obj: Any) -> None:
            self.added.append(obj)

        async def execute(self, _stmt: Any) -> Any:
            res = MagicMock()
            res.scalar_one_or_none.return_value = self.row
            return res

        async def commit(self) -> None:
            if self.fail_commit:
                raise SQLAlchemyError("commit failed")
            self.commits += 1

        async def rollback(self) -> None:
            self.rollbacks += 1

    upsert_sess = _UpsertSession(existing)
    c_key = await svc.store(
        scope=scope,
        analyzed=analyzed,
        sentences=[CachedSentence(text="Updated sales $200 million.", citations=[{"chunk_id": "c2"}])],
        query_embedding=[0.2] * 4,
        session=upsert_sess,  # type: ignore[arg-type]
    )
    assert c_key == existing.cache_key
    assert upsert_sess.added == []
    assert upsert_sess.commits == 1
    assert existing.is_valid is True
    assert existing.hit_count == 0
    assert existing.question_text == "original question text"
    assert existing.citations == [{"chunk_id": "c2"}]
    assert svc.stats.stores == 1

    fail_store_sess = _UpsertSession(existing, fail_commit=True)
    assert (
        await svc.store(
            scope=scope,
            analyzed=analyzed,
            sentences=[CachedSentence(text="Retry store.", citations=[])],
            query_embedding=[0.3] * 4,
            session=fail_store_sess,  # type: ignore[arg-type]
        )
        == existing.cache_key
    )
    assert fail_store_sess.rollbacks == 1
    assert svc.stats.semantic_errors == 3
    assert svc.stats.stores == 2


@pytest.mark.asyncio
async def test_chat_bypass_corpus_hints_and_persist_audit_traces_characterization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin _has_exact_cache_bypass corpus-form fallback and _persist_assistant_turn audit logs."""
    from datetime import UTC, datetime

    import app.api.routes.chat as chat_mod
    from app.api.schemas import DoneEvent, SentenceEvent
    from app.cache.answer_cache import AnswerCacheService, CachedSentence
    from app.db.models import AuditLog
    from app.graph.nodes.analyze import analyze_question

    kv_store: dict[str, str] = {}

    class _MemRedis:
        async def command(self, *parts: str | float) -> Any:
            return kv_store.get(str(parts[1])) if str(parts[0]).upper() == "GET" else "OK"

        async def pipeline(self, cmds: list[tuple[str | float, ...]]) -> list[Any]:
            out: list[Any] = []
            for parts in cmds:
                if str(parts[0]).upper() == "SET":
                    kv_store[str(parts[1])] = str(parts[2])
                    out.append("OK")
                else:
                    out.append(1)
            return out

    scope = AccessScope(user_id=uuid.uuid4(), role="analyst", allowed_tickers=frozenset({"AAPL"}))
    q = "According to Apple's fiscal 2025 filing, what were net sales?"
    analyzed_10k = analyze_question(
        q,
        scope=scope,
        available_forms_by_ticker={"AAPL": ("10-K",), "AAPL:2025": ("10-K",)},
    )
    assert analyzed_10k.resolved_filing_types == ("10-K",)
    cache_svc = AnswerCacheService(redis_client=_MemRedis(), semantic_enabled=False)  # type: ignore[arg-type]
    await cache_svc.store(
        scope=scope,
        analyzed=analyzed_10k,
        sentences=[CachedSentence(text="Net sales were $100 million.", citations=[])],
    )

    class _HintsAndAuditSession:
        def __init__(self) -> None:
            self.added: list[Any] = []
            self.commits = 0

        def add(self, obj: Any) -> None:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            self.added.append(obj)

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            self.commits += 1

        async def execute(self, stmt: Any) -> MagicMock:
            res = MagicMock()
            if "FROM filings" in str(stmt):
                res.all.return_value = [("AAPL", 2025, "10-K")]
            else:
                res.all.return_value = []
            return res

    sess = _HintsAndAuditSession()
    assert (
        await chat_mod._has_exact_cache_bypass(
            scope=scope,
            question_text=q,
            thread_id=None,
            session=sess,  # type: ignore[arg-type]
            now=datetime.now(UTC),
            redis_client=_MemRedis(),  # type: ignore[arg-type]
        )
        is True
    )

    monkeypatch.setattr(chat_mod, "attach_score", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_mod, "should_sample_online_judge", lambda _tid: False)
    await chat_mod._persist_assistant_turn(
        sess,  # type: ignore[arg-type]
        scope=scope,
        thread_id=uuid.uuid4(),
        question_text=q,
        emitted=[SentenceEvent(text="Net sales were $100 million.", citations=[]), DoneEvent(cached=False, mode="normal", trace_id="t1")],
        sentences=["Net sales were $100 million."],
        citations=[],
        last_notice=None,
        done_mode="normal",
        trace_id="t1",
        fallback_text=None,
        validation_traces=[{"event": "notice", "failure_reason": "ungrounded_number"}],
        retrieval_traces=[{"reason": "partial_retrieval_empty"}],
    )
    audit_actions = [o.action for o in sess.added if isinstance(o, AuditLog)]
    assert audit_actions == ["response_withheld", "idk_retrieval_trace"]
    assert sess.commits == 1
