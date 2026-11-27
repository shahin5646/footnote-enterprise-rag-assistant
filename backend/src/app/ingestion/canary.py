"""Canary retrieval verification suite run after ingestion, deploy, or model changes (§12a, M5).

Runs 30-100 known question-to-passage pairs (canary_v1.yaml) using $0.00 Postgres FTS
(or pluggable retrieval function), tracks Recall@k, and emits an alert when recall drops
beyond the configured tolerance (TBD: owner? via CANARY_DROP_TOLERANCE or CLI flag).
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
import yaml
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.logger import write_audit_event
from app.auth.scope import AccessScope
from app.core.config import settings
from app.db.engine import async_session_maker
from app.retrieval.queries import full_text_search_chunks

logger = structlog.get_logger(__name__)

CanarySearchFn = Callable[[AsyncSession, str, AccessScope, int], Awaitable[Sequence[Any]]]
CanaryAlertFn = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class CanaryPair:
    """One verified question-to-passage canary pair."""

    pair_id: str
    ticker: str
    filing: str
    accession: str
    primary_page: int
    acceptable_pages: tuple[int, ...]
    question: str
    keywords_query: str


@dataclass(frozen=True)
class CanaryResult:
    """Aggregated canary run outcome and optional regression alert."""

    total_pairs: int
    hits: int
    recall_at_k: float
    k: int
    baseline_recall: float | None
    tolerance: float | None
    drop: float | None
    alert_triggered: bool
    missed_ids: list[str] = field(default_factory=list)


def default_canary_dataset_path() -> Path:
    return Path(__file__).resolve().parents[3] / "evals" / "datasets" / "canary_v1.yaml"


def load_canary_pairs(path: Path | None = None) -> tuple[list[CanaryPair], int, float | None]:
    """Load canary pairs, k, and dataset tolerance from YAML."""
    target = path or default_canary_dataset_path()
    if not target.is_file():
        raise FileNotFoundError(f"Canary dataset not found at {target}")
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    k = int(data.get("k", 5))
    tol = data.get("tolerance")
    eff_tol = float(tol) if tol is not None else None

    pairs: list[CanaryPair] = []
    for raw in data.get("pairs", []):
        pairs.append(
            CanaryPair(
                pair_id=str(raw["id"]),
                ticker=str(raw["ticker"]).upper(),
                filing=str(raw["filing"]),
                accession=str(raw["accession"]),
                primary_page=int(raw["primary_page"]),
                acceptable_pages=tuple(int(p) for p in (raw.get("acceptable_pages") or [raw["primary_page"]])),
                question=str(raw["question"]),
                keywords_query=str(raw.get("keywords_query") or raw["question"]),
            )
        )
    return pairs, k, eff_tol


async def _default_fts_search(
    session: AsyncSession, query: str, scope: AccessScope, limit: int
) -> Sequence[Any]:
    return await full_text_search_chunks(session=session, query=query, scope=scope, limit=limit)


def _chunk_matches_pair(chunk: Any, pair: CanaryPair) -> bool:
    c_ticker = str(getattr(chunk, "company_ticker", "")).upper()
    c_page = int(getattr(chunk, "printed_page", -1) or -1)
    c_acc = getattr(chunk, "accession", None) or (
        (getattr(chunk, "metadata_", None) or {}).get("accession")
    )
    allowed_pages = set(pair.acceptable_pages) | {pair.primary_page}
    return c_ticker == pair.ticker and str(c_acc or "") == pair.accession and c_page in allowed_pages


async def run_canary_suite(
    session: AsyncSession,
    *,
    dataset_path: Path | None = None,
    search_fn: CanarySearchFn | None = None,
    baseline_recall: float | None = None,
    tolerance: float | None = None,
    alert_cb: CanaryAlertFn | None = None,
) -> CanaryResult:
    """Evaluate all canary pairs ($0.00 FTS default) and alert if recall drops past tolerance."""
    pairs, k, dataset_tol = load_canary_pairs(dataset_path)
    eff_tol = (
        tolerance
        if tolerance is not None
        else (settings.CANARY_DROP_TOLERANCE if settings.CANARY_DROP_TOLERANCE is not None else dataset_tol)
    )
    eff_search = search_fn or _default_fts_search

    hits = 0
    missed_ids: list[str] = []
    for pair in pairs:
        scope = AccessScope(
            user_id=uuid.uuid4(),
            role="analyst",
            allowed_tickers=frozenset({pair.ticker}),
        )
        chunks = await eff_search(session, pair.keywords_query, scope, k)
        if any(_chunk_matches_pair(c, pair) for c in list(chunks)[:k]):
            hits += 1
        else:
            missed_ids.append(pair.pair_id)

    recall = (hits / len(pairs)) if pairs else 0.0
    drop = (baseline_recall - recall) if baseline_recall is not None else None
    alert_triggered = bool(
        drop is not None and eff_tol is not None and drop > eff_tol
    )

    if alert_triggered:
        payload: dict[str, Any] = {
            "total_pairs": len(pairs),
            "hits": hits,
            "recall_at_k": round(recall, 4),
            "baseline_recall": round(baseline_recall or 0.0, 4),
            "drop": round(drop or 0.0, 4),
            "tolerance": eff_tol,
            "missed_ids": missed_ids,
        }
        logger.error("canary_recall_drop_alert", **payload)
        await write_audit_event(
            session,
            actor_id=None,
            action="canary_recall_drop_alert",
            target_type="canary_set",
            target_id="canary_v1",
            metadata=payload,
        )
        if alert_cb is not None:
            await alert_cb("canary_recall_drop_alert", payload)

    return CanaryResult(
        total_pairs=len(pairs),
        hits=hits,
        recall_at_k=recall,
        k=k,
        baseline_recall=baseline_recall,
        tolerance=eff_tol,
        drop=drop,
        alert_triggered=alert_triggered,
        missed_ids=missed_ids,
    )


async def _async_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Footnote Post-Ingestion Canary Suite (§12a)")
    parser.add_argument("--baseline", type=float, default=None, help="Baseline Recall@k to compare against")
    parser.add_argument(
        "--tolerance",
        type=float,
        default=None,
        help="Allowed recall drop before alerting (default: CANARY_DROP_TOLERANCE / TBD)",
    )
    args = parser.parse_args(argv)

    async with async_session_maker() as session, session.begin():
        res = await run_canary_suite(
            session,
            baseline_recall=args.baseline,
            tolerance=args.tolerance,
        )

    tol_str = f"{res.tolerance:.3f}" if res.tolerance is not None else "TBD: owner?"
    print(
        f"Canary v1 (n={res.total_pairs}, k={res.k}): "
        f"Recall@{res.k}={res.hits}/{res.total_pairs} ({res.recall_at_k*100:.1f}%) | "
        f"tolerance={tol_str} | alert={res.alert_triggered}"
    )
    if res.missed_ids:
        print(f"Missed canary IDs: {res.missed_ids}")
    return 1 if res.alert_triggered else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_async_main()))
