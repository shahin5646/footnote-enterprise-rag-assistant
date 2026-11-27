"""Hermetic $0.00 tests for M8 alert triggers and operational runbook completeness."""

from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.schemas import CitationPayload, DoneEvent, SentenceEvent
from app.core.config import settings
from app.ingestion.canary import run_canary_suite
from app.ingestion.queue import emit_ingestion_failure_alert
from app.resilience.telemetry import StageLatencyTracker
from app.safety.bulk_extraction import BulkExtractionDetector
from app.tracing.scoring import check_online_score_alert, run_online_checks

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNBOOKS_DIR = REPO_ROOT / "docs" / "runbooks"


def test_runbooks_directory_exists_and_all_links_resolve() -> None:
    """Verify M8 runbook index and every linked operational runbook exist cleanly with no secrets."""
    index_path = RUNBOOKS_DIR / "README.md"
    assert index_path.is_file()
    index_text = index_path.read_text(encoding="utf-8")

    linked_files = sorted(set(re.findall(r"\(\./([a-z0-9_]+\.md)\)", index_text)))
    assert len(linked_files) >= 4
    for fname in linked_files:
        target = RUNBOOKS_DIR / fname
        assert target.is_file(), f"Missing runbook referenced in index: {fname}"
        body = target.read_text(encoding="utf-8")
        assert "**Owner:** Project Maintainer" in body
        assert "sk-" not in body


def test_online_quality_alert_fires_on_score_drop_and_stays_silent_when_healthy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """check_online_score_alert fires on failed schema, citation, or leak checks and is silent when green."""
    healthy_events = [
        SentenceEvent(
            text="Apple iPhone net sales were $209,586 million.",
            citations=[
                CitationPayload(
                    chunk_id="c1",
                    company="AAPL",
                    form="10-K",
                    fiscal_year=2025,
                    printed_page=23,
                    source_url="https://www.sec.gov/example",
                    label="Apple, 10-K, FY2025, p. 23",
                )
            ],
        ),
        DoneEvent(cached=False, mode="normal", trace_id="tr-ok"),
    ]
    healthy_scores = run_online_checks(healthy_events)
    cb_calls: list[dict[str, object]] = []
    assert check_online_score_alert(healthy_scores, trace_id="tr-ok", alert_callback=cb_calls.append) is None
    assert cb_calls == []

    broken_events = [
        SentenceEvent(text="Contact leak-test@example.com for uncited data.", citations=[]),
    ]
    broken_scores = run_online_checks(broken_events)
    with caplog.at_level(logging.WARNING):
        alert = check_online_score_alert(
            broken_scores, trace_id="tr-bad", alert_callback=cb_calls.append
        )
    assert alert is not None
    assert alert["event"] == "online_quality_alert"
    assert alert["trace_id"] == "tr-bad"
    assert set(alert["failed_checks"]) == {"schema_valid", "citations_present", "no_sensitive_leak"}
    assert len(cb_calls) == 1
    assert "online_quality_alert" in caplog.text
    assert "leak-test@example.com" not in caplog.text


@pytest.mark.asyncio
async def test_stage_budget_bulk_ingestion_and_canary_alerts_fire() -> None:
    """Verify StageLatencyTracker, BulkExtractionDetector, ingestion dead-letter, and canary alerts fire."""
    stage_alerts: list[dict[str, object]] = []
    tracker = StageLatencyTracker(alert_callback=stage_alerts.append)
    tracker.record("retrieve", 950.0)
    assert len(stage_alerts) == 1
    assert stage_alerts[0]["event"] == "stage_budget_exceeded"

    bulk_alerts: list[dict[str, object]] = []
    detector = BulkExtractionDetector(max_requests=2, window_seconds=60, alert_callback=bulk_alerts.append)
    uid = uuid.uuid4()
    assert (await detector.check_and_record(uid, target_key="k1", endpoint="/chat/stream")).allowed is True
    assert (await detector.check_and_record(uid, target_key="k2", endpoint="/chat/stream")).allowed is True
    denied = await detector.check_and_record(uid, target_key="k3", endpoint="/chat/stream")
    assert denied.allowed is False
    assert denied.alert_triggered is True
    assert len(bulk_alerts) == 1
    assert bulk_alerts[0]["event"] == "bulk_extraction_alert"

    class _FakeSession:
        def __init__(self) -> None:
            self.added: list[object] = []

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def flush(self) -> None:
            return None

    fake_sess = _FakeSession()
    cb_mock = AsyncMock()
    job = SimpleNamespace(
        id=uuid.uuid4(),
        accession="0000320193-25-000079",
        company_ticker="AAPL",
        form="10-K",
        status="dead",
        attempts=3,
        max_attempts=3,
    )
    await emit_ingestion_failure_alert(
        fake_sess,  # type: ignore[arg-type]
        job=job,  # type: ignore[arg-type]
        reason="Simulated max retry exhaustion",
        alert_cb=cb_mock,
    )
    cb_mock.assert_awaited_once()
    assert cb_mock.await_args is not None
    assert cb_mock.await_args.args[0] == "ingestion_failure_alert"

    canary_cb = AsyncMock()
    res = await run_canary_suite(
        fake_sess,  # type: ignore[arg-type]
        search_fn=AsyncMock(return_value=[]),
        baseline_recall=1.0,
        tolerance=settings.CANARY_DROP_TOLERANCE,
        alert_cb=canary_cb,
    )
    assert res.alert_triggered is True
    assert res.recall_at_k == 0.0
    canary_cb.assert_awaited_once()
    assert canary_cb.await_args is not None
    assert canary_cb.await_args.args[0] == "canary_recall_drop_alert"


@pytest.mark.asyncio
async def test_online_judge_5_percent_sampling_and_egress_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify deterministic 5% sampling, egress rejection on private data, and score+alert emission."""
    import json

    import yaml

    from app.tracing.scoring import maybe_run_online_judge_sample, should_sample_online_judge

    assert settings.ONLINE_JUDGE_SAMPLE_RATE == 0.0
    render_cfg = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
    api_svc = next(s for s in render_cfg["services"] if s["name"] == "footnote-api")
    api_env = {e["key"]: e.get("value") for e in api_svc["envVars"]}
    assert api_env["ONLINE_JUDGE_SAMPLE_RATE"] == "0.05"

    # Over 1,000 trace IDs, deterministic hash hits ~5% (expect strictly within 25..75)
    hits = sum(
        1 for i in range(1000) if should_sample_online_judge(f"trace-{i}", sample_rate=0.05)
    )
    assert 25 <= hits <= 75
    assert should_sample_online_judge("trace-1", sample_rate=0.0) is False

    # Private data refuses before HTTP when routing through a non-OpenAI gateway
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example.com/v1")
    with pytest.raises(PermissionError):
        await maybe_run_online_judge_sample(
            trace_id="tr-priv",
            question="Q",
            passages=["Passage"],
            answer="Answer",
            is_public_data=False,
            sample_rate=1.0,
        )

    # Mock LLM invoke + attach_score at $0.00 to verify failed judge emits alert & score=0.0
    monkeypatch.setattr(settings, "JUDGE_CHAT_MODEL", "gpt-5.4-nano-2026-03-17")
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk-ci")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk-ci")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")

    import app.graph.llm as llm_mod
    import app.tracing.scoring as scoring_mod

    monkeypatch.setattr(
        llm_mod,
        "invoke_chat_with_retry",
        AsyncMock(
            return_value=SimpleNamespace(
                content=json.dumps(
                    {
                        "supported": False,
                        "relevancy_score": 0.4,
                        "quoted_evidence": "",
                        "reason": "Number mismatch",
                    }
                )
            )
        ),
    )
    attached: list[tuple[str, float]] = []

    async def _fake_attach(trace_id: str, name: str, value: float, **_kw: object) -> bool:
        _ = trace_id
        attached.append((name, value))
        return True

    monkeypatch.setattr(scoring_mod, "attach_score", _fake_attach)
    sample_alerts: list[dict[str, object]] = []
    res = await maybe_run_online_judge_sample(
        trace_id="tr-sample",
        question="What was sales?",
        passages=["Sales were $100 million."],
        answer="Sales were $200 million.",
        is_public_data=True,
        sample_rate=0.05,
        rng_fn=lambda: 0.01,
        alert_callback=sample_alerts.append,
    )
    assert res.sampled is True
    assert res.supported is False
    assert res.alert_triggered is True
    assert ("online_judge_faithfulness", 0.0) in attached
    assert ("online_judge_relevancy", 0.4) in attached
    assert len(sample_alerts) == 1
    assert sample_alerts[0]["failed_checks"] == ["online_judge_faithfulness"]
