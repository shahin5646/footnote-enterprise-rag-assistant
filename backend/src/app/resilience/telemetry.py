"""Per-stage latency telemetry, stage budgets, percentile computation, and budget alerts (§9, §11b)."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# ASSUMED (confirm): per-stage latency budgets fitting the 10-second overall p95 target (§9a / brief).
DEFAULT_STAGE_BUDGETS_MS: dict[str, float] = {
    "analyze": 50.0,
    "cache": 120.0,
    "retrieve": 800.0,
    "rerank": 600.0,
    "generate": 5000.0,
    "claim_check": 2000.0,
    "first_token": 3000.0,
    "generation_tail": 4000.0,
}

StageAlertCallback = Callable[[dict[str, Any]], None]


def percentile_ms(values: list[float], p: float) -> float:
    """Compute percentile `p` in [0, 100] over millisecond samples."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


@dataclass(frozen=True)
class StageSummary:
    """Percentile and budget compliance stats for one pipeline stage."""

    stage: str
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    budget_ms: float
    over_budget_count: int


class StageLatencyTracker:
    """Collects per-stage timings and emits alerts when stage budgets are exceeded."""

    def __init__(
        self,
        *,
        budgets_ms: dict[str, float] | None = None,
        alert_callback: StageAlertCallback | None = None,
    ) -> None:
        self.budgets_ms = dict(DEFAULT_STAGE_BUDGETS_MS)
        if budgets_ms:
            self.budgets_ms.update(budgets_ms)
        self.alert_callback = alert_callback
        self._samples: dict[str, list[float]] = {}
        self.alerts: list[dict[str, Any]] = []

    def record(self, stage: str, duration_ms: float) -> None:
        """Record one stage duration and fire an alert if it breaches its stage budget."""
        val = max(0.0, float(duration_ms))
        self._samples.setdefault(stage, []).append(val)
        budget = self.budgets_ms.get(stage)
        if budget is not None and val > budget:
            alert = {
                "event": "stage_budget_exceeded",
                "stage": stage,
                "duration_ms": round(val, 2),
                "budget_ms": budget,
            }
            self.alerts.append(alert)
            logger.warning(
                "stage_budget_exceeded stage=%s duration_ms=%.2f budget_ms=%.2f",
                stage,
                val,
                budget,
            )
            if self.alert_callback is not None:
                self.alert_callback(alert)

    def summaries(self) -> dict[str, StageSummary]:
        """Compute p50, p95, p99 and budget breaches per observed stage."""
        out: dict[str, StageSummary] = {}
        for stage, vals in sorted(self._samples.items()):
            budget = self.budgets_ms.get(stage, float("inf"))
            over = sum(1 for v in vals if v > budget)
            out[stage] = StageSummary(
                stage=stage,
                count=len(vals),
                p50_ms=percentile_ms(vals, 50),
                p95_ms=percentile_ms(vals, 95),
                p99_ms=percentile_ms(vals, 99),
                budget_ms=budget,
                over_budget_count=over,
            )
        return out

    def slowest_stage(self) -> StageSummary | None:
        """Return the stage with highest p95 latency."""
        all_sums = self.summaries()
        if not all_sums:
            return None
        return max(all_sums.values(), key=lambda s: s.p95_ms)
