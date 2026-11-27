"""Hermetic $0.00 tests for M5 Step 4 canary set (30+ pairs) and drop alert."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from app.db.models import AuditLog
from app.ingestion import worker as worker_mod
from app.ingestion.canary import CanaryResult, load_canary_pairs, run_canary_suite

BACKEND_DIR = Path(__file__).resolve().parents[2]


def test_canary_v1_dataset_size_and_no_heldout_leakage() -> None:
    pairs, k, tol = load_canary_pairs()
    assert 30 <= len(pairs) <= 100
    assert k == 5
    assert tol == 0.05  # provisional, set from N local runs; tighten after first live runs

    # Confirm zero heldout questions from golden_v1 leaked into canary_v1
    g1 = yaml.safe_load((BACKEND_DIR / "evals" / "datasets" / "golden_v1.yaml").read_text(encoding="utf-8"))
    heldout_qs = {q["question"] for q in g1["questions"] if q["split"] == "heldout"}
    for p in pairs:
        assert p.question not in heldout_qs
        assert p.accession
        assert p.primary_page > 0


@pytest.mark.asyncio
async def test_canary_suite_passes_and_fires_alert_on_recall_drop() -> None:
    pairs, _, _ = load_canary_pairs()
    by_query = {p.keywords_query: p for p in pairs}

    async def _all_hit(_s, query: str, scope, _limit: int):
        p = by_query[query]
        assert p.ticker in scope.allowed_tickers
        return [
            SimpleNamespace(
                company_ticker=p.ticker,
                printed_page=p.primary_page,
                metadata_={"accession": p.accession},
            )
        ]

    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    alerts: list[tuple[str, dict]] = []

    async def _on_alert(name: str, payload: dict) -> None:
        alerts.append((name, payload))

    ok_res = await run_canary_suite(
        session,
        search_fn=_all_hit,
        baseline_recall=1.0,
        tolerance=0.05,
        alert_cb=_on_alert,
    )
    assert ok_res.total_pairs == len(pairs)
    assert ok_res.hits == len(pairs)
    assert ok_res.recall_at_k == 1.0
    assert ok_res.alert_triggered is False
    assert alerts == []

    # Simulate regression: drop recall below tolerance (drop = 0.25 > 0.05) -> raises alert + audit_log
    fail_queries = {p.keywords_query for p in pairs[:8]}

    async def _regressed_hit(_s, query: str, scope, limit: int):
        if query in fail_queries:
            return []
        return await _all_hit(_s, query, scope, limit)

    added: list[object] = []
    session.add = MagicMock(side_effect=lambda obj: added.append(obj))

    bad_res = await run_canary_suite(
        session,
        search_fn=_regressed_hit,
        baseline_recall=1.0,
        tolerance=0.05,
        alert_cb=_on_alert,
    )
    assert bad_res.hits == len(pairs) - 8
    assert bad_res.alert_triggered is True
    assert len(bad_res.missed_ids) == 8
    assert len(alerts) == 1
    assert alerts[0][0] == "canary_recall_drop_alert"
    assert any(isinstance(o, AuditLog) and o.action == "canary_recall_drop_alert" for o in added)


@pytest.mark.asyncio
async def test_run_worker_loop_triggers_canary_after_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeSessionCtx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def begin(self):
            return self

    canary_calls: list[float | None] = []

    async def _fake_process(_session, *, worker_id: str, allow_dirty: bool = True):
        assert worker_id == "test-worker"
        assert allow_dirty is True
        return SimpleNamespace(
            claimed=True,
            final_status="completed",
            job_id="job-1",
            accession="0000320193-25-000079",
            rows_written=10,
            embedding_calls=1,
        )

    async def _fake_canary(_session, *, baseline_recall: float | None = None):
        canary_calls.append(baseline_recall)
        return CanaryResult(
            total_pairs=32,
            k=5,
            hits=32,
            recall_at_k=1.0,
            baseline_recall=baseline_recall,
            tolerance=None,
            drop=0.0,
            alert_triggered=False,
        )

    monkeypatch.setattr(worker_mod, "async_session_maker", lambda: _FakeSessionCtx())
    monkeypatch.setattr(worker_mod, "process_single_job", _fake_process)
    monkeypatch.setattr(worker_mod, "run_canary_suite", _fake_canary)

    processed = await worker_mod.run_worker_loop(
        worker_id="test-worker",
        max_jobs=1,
        run_canary_after_batch=True,
        canary_baseline_recall=0.95,
    )
    assert processed == 1
    assert canary_calls == [0.95]
