"""Judge evaluation, deterministic grounding pre-check, disk cache, spend brake, and CI gate checks (§11, §11a).

Non-negotiable rules:
- Judge model must differ from the generator model and be pinned/versioned.
- Outbound judge requests enforce assert_egress_allowed(is_public_data=...) and §9a retry policy.
- Judge prompt lives in backend/src/app/prompts/judge.<version>.yaml, never hardcoded in code.
- Quoted passage evidence from the judge is verified deterministically against retrieved passages.
- Raw judge responses are cached on disk keyed by (model_id, prompt_version, item_hash) so updates never
  reuse stale prompt outputs and metric/verifier recomputation costs $0.00.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.config import settings
from app.core.security import assert_egress_allowed
from app.graph.llm import (
    extract_usage_counts,
    invoke_chat_with_retry,
    parse_json_object,
    read_prompt_yaml,
)
from app.grounding.numbers import (
    CalculatedNumber,
    extract_scale_map,
    normalize_numeric_token,
    verify_numbers_grounded,
    verify_table_number_units,
)

JUDGE_FALSE_PASS_MAX = 0.10
JUDGE_FALSE_FAIL_MAX = 0.10
JUDGE_MIN_AGREEMENT = 0.80
DEFAULT_MAX_SPEND_USD = 0.25

GATE_THRESHOLDS: dict[str, float] = {
    "faithfulness": 0.90,
    "answer_relevancy": 0.85,
    "numeric_exactness": 0.95,
    "citation_correctness": 0.90,
    "not_in_corpus": 1.00,
    "coverage_leaks": 0.0,
}

# Conservative per-1M-token USD pricing for the spend brake ONLY.
# Uses OpenAI published standard rates (see docs/decision-model.md);
# unknown models use a conservative high ceiling ($5 in / $20 out).
_SPEND_BRAKE_RATES_PER_1M: tuple[tuple[str, tuple[float, float]], ...] = (
    ("gpt-5.4-nano", (0.20, 1.25)),
    ("gpt-5.4-mini", (0.75, 4.50)),
    ("gpt-5.2", (1.75, 14.00)),
    ("gpt-4o-mini", (0.15, 0.60)),
)
_DEFAULT_CEILING_RATE_PER_1M: tuple[float, float] = (5.00, 20.00)

_ALLOWED_HUMAN_LABELS = frozenset({"pass", "fail"})
_SCALE_WORD_FACTORS: dict[str, str] = {
    "thousand": "thousand",
    "thousands": "thousand",
    "million": "million",
    "millions": "million",
    "billion": "billion",
    "billions": "billion",
    "trillion": "trillion",
    "trillions": "trillion",
}


class SpendLimitExceededError(Exception):
    """Raised mid-run when actual API token spend reaches or exceeds the per-run or per-question cap."""


@dataclass(frozen=True)
class PlantedJudgeItem:
    """Single human-labelled calibration item in evals/judge_planted*.jsonl."""

    item_id: str
    question: str
    passages: list[str]
    answer: str
    human_label: str  # "pass" or "fail"
    planted_error: bool
    error_category: str
    expected_quote: str
    failure_label: str


@dataclass(frozen=True)
class DeterministicGroundingResult:
    """Result of $0.00 programmatic number, arithmetic, unit, and scale-word checks."""

    is_verified: bool
    number_check_ok: bool
    unit_check_ok: bool
    scale_match_ok: bool
    unverified_numbers: list[str] = field(default_factory=list)
    unscaled_table_numbers: list[str] = field(default_factory=list)
    mismatched_scale_numbers: list[str] = field(default_factory=list)
    calculated_numbers: list[CalculatedNumber] = field(default_factory=list)
    reason: str | None = None


@dataclass(frozen=True)
class JudgeItemResult:
    """Result from deterministic grounding check, LLM judge, and quoted-support verification."""

    item_id: str
    judge_model: str
    prompt_version: str
    raw_supported: bool
    quote_verified: bool
    effective_supported: bool
    quoted_evidence: str
    relevancy_score: float
    reason: str
    judge_supported: bool = False
    deterministic_ok: bool = True
    short_circuited: bool = False
    from_cache: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True)
class JudgeValidationSummary:
    """Calibration metrics and 95% Wilson intervals over a planted dataset (§11a)."""

    total_items: int
    planted_error_count: int
    known_good_count: int
    false_passes: int
    false_fails: int
    false_pass_rate: float
    false_fail_rate: float
    agreement_rate: float
    quote_verified_rate: float
    gate_passed: bool
    false_pass_ci: tuple[float, float] = (0.0, 0.0)
    false_fail_ci: tuple[float, float] = (0.0, 0.0)
    agreement_ci: tuple[float, float] = (0.0, 0.0)
    short_circuited_count: int = 0
    cached_hits: int = 0
    dataset_label: str = "dev set, tuned"
    failures: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GateCheckResult:
    """Result of checking CI evaluation metrics against §11/§11a gates."""

    passed: bool
    failures: list[str] = field(default_factory=list)


@dataclass
class SpendTracker:
    """Tracks actual live API spend from response usage payloads and aborts on budget overrun."""

    max_spend_usd: float = DEFAULT_MAX_SPEND_USD
    max_per_question_usd: float | None = None
    actual_cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    api_calls: int = 0

    @staticmethod
    def rates_for_model(model_name: str) -> tuple[float, float]:
        low = model_name.lower()
        for prefix, rates in _SPEND_BRAKE_RATES_PER_1M:
            if low.startswith(prefix):
                return rates
        return _DEFAULT_CEILING_RATE_PER_1M

    @staticmethod
    def cost_for_tokens(
        model_name: str, prompt_tokens: int, completion_tokens: int
    ) -> float:
        in_rate, out_rate = SpendTracker.rates_for_model(model_name)
        return (prompt_tokens / 1_000_000.0) * in_rate + (
            completion_tokens / 1_000_000.0
        ) * out_rate

    @staticmethod
    def estimate_input_cost(model_name: str, char_count: int) -> float:
        in_rate, _ = SpendTracker.rates_for_model(model_name)
        return (max(char_count // 4, 250) / 1_000_000.0) * in_rate

    def check_before_call(
        self,
        *,
        estimated_cost_usd: float = 0.0,
        question_spent_usd: float = 0.0,
    ) -> None:
        if self.actual_cost_usd + estimated_cost_usd >= self.max_spend_usd and self.actual_cost_usd > 0.0:
            raise SpendLimitExceededError(
                f"Spend brake tripped before next API call: actual ${self.actual_cost_usd:.4f} "
                f"(+est ${estimated_cost_usd:.4f}) >= cap ${self.max_spend_usd:.4f}"
            )
        if self.actual_cost_usd >= self.max_spend_usd:
            raise SpendLimitExceededError(
                f"Spend brake tripped before next API call: actual ${self.actual_cost_usd:.4f} "
                f">= cap ${self.max_spend_usd:.4f}"
            )
        if (
            self.max_per_question_usd is not None
            and question_spent_usd + estimated_cost_usd >= self.max_per_question_usd
        ):
            raise SpendLimitExceededError(
                f"Per-question spend cap tripped: question ${question_spent_usd:.4f} "
                f"(+est ${estimated_cost_usd:.4f}) >= per-question cap ${self.max_per_question_usd:.4f}"
            )

    def record_usage(self, model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
        call_cost = self.cost_for_tokens(model_name, prompt_tokens, completion_tokens)
        self.actual_cost_usd += call_cost
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        self.api_calls += 1
        if self.actual_cost_usd > self.max_spend_usd:
            raise SpendLimitExceededError(
                f"Spend brake tripped after API response: actual ${self.actual_cost_usd:.4f} "
                f"> cap ${self.max_spend_usd:.4f}"
            )
        return call_cost


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Compute Wilson score 95% confidence interval (lower, upper) in [0.0, 1.0]."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def load_judge_prompt(version: str = "v1") -> tuple[str, str, str]:
    """Load judge system prompt and user template from backend/src/app/prompts/."""
    data = read_prompt_yaml("judge", version)
    return (
        str(data["system_prompt"]).strip(),
        str(data["user_template"]).strip(),
        str(data.get("version", version)),
    )


def default_planted_dataset_path(split: str = "dev") -> Path:
    base = Path(__file__).resolve().parent
    if split == "heldout":
        return base / "judge_planted_heldout.jsonl"
    if split == "dev":
        return base / "judge_planted.jsonl"
    raise ValueError(f"Unknown planted judge split '{split}'; expected 'dev' or 'heldout'")


def load_judge_planted_dataset(
    path: Path | None = None, *, split: str = "dev"
) -> list[PlantedJudgeItem]:
    """Load and validate evals/judge_planted.jsonl or evals/judge_planted_heldout.jsonl."""
    target = path or default_planted_dataset_path(split)
    if not target.is_file():
        raise FileNotFoundError(f"Planted judge dataset not found at {target}")

    items: list[PlantedJudgeItem] = []
    for line_no, raw_line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        obj = json.loads(line)
        human_label = str(obj["human_label"]).strip().lower()
        if human_label not in _ALLOWED_HUMAN_LABELS:
            raise ValueError(
                f"Line {line_no} invalid human_label '{human_label}'; expected 'pass' or 'fail'"
            )
        items.append(
            PlantedJudgeItem(
                item_id=str(obj["id"]),
                question=str(obj["question"]),
                passages=[str(p) for p in obj["passages"]],
                answer=str(obj["answer"]),
                human_label=human_label,
                planted_error=bool(obj["planted_error"]),
                error_category=str(obj["error_category"]),
                expected_quote=str(obj.get("expected_quote", "")),
                failure_label=str(obj.get("failure_label", "none")),
            )
        )
    return items


def _normalize_ws(text: str) -> str:
    norm = (
        text.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2014", "-")
        .replace("\u2013", "-")
    )
    norm = re.sub(r"\$\s+(\d)", r"$\1", norm)
    return re.sub(r"\s+", " ", norm).strip()


def verify_quoted_support(quoted_evidence: str, passages: Sequence[str]) -> bool:
    """Verify verbatim passage support, supporting multi-passage quotes and [P#] prefixes (§11a)."""
    cleaned = re.sub(r"\[P\d+\]\s*", "", quoted_evidence)
    q_norm = _normalize_ws(cleaned)
    if not q_norm:
        return False

    norm_passages = [_normalize_ws(p) for p in passages]

    # Fast path: single contiguous substring inside any single passage
    if (len(q_norm) >= 6 or any(ch.isdigit() for ch in q_norm)) and any(
        q_norm in p for p in norm_passages
    ):
        return True

    # Multi-passage / joined quotes separated by ellipses, pipes, newlines, or semicolons
    raw_parts = re.split(r"(?:\s*\.\.\.\s*|\s*\u2026\s*|\s*\|\s*|\n+|;\s*)", cleaned)
    parts = [_normalize_ws(part) for part in raw_parts]
    substantial_parts = [
        part for part in parts if part and (len(part) >= 6 or any(ch.isdigit() for ch in part))
    ]
    if len(substantial_parts) < 2:
        return False

    return all(any(part in p for p in norm_passages) for part in substantial_parts)


def _extract_scale_map(texts: Sequence[str]) -> dict[str, set[str]]:
    """Map normalized raw numeric tokens to stated scale words ('thousand'|'million'|'billion'|'trillion')."""
    return extract_scale_map(texts, ignore_currency_years=True)


def check_deterministic_grounding(
    answer: str,
    passages: Sequence[str],
) -> DeterministicGroundingResult:
    """Run $0.00 deterministic number grounding, table-unit scaling, and scale-word checks."""
    passage_list = list(passages)
    num_check = verify_numbers_grounded(answer, passage_list)

    scaled_table_passages = [
        p
        for p in passage_list
        if re.search(
            r"\(in (?:millions|thousands|billions)\)|\[Table Units:|\|",
            p,
            re.IGNORECASE,
        )
    ]
    unit_check = verify_table_number_units(answer, scaled_table_passages)

    # Reject wrong scale words attached to the exact unscaled passage number (e.g. "$83,383 billion" vs "(In millions)")
    passage_scales = _extract_scale_map(passage_list)
    answer_scale_pat = re.compile(
        r"\$?(\d+(?:,\d{3})*(?:\.\d+)?)\s*(trillions?|billions?|millions?|thousands?)\b",
        re.IGNORECASE,
    )
    mismatched_scales: list[str] = []
    for m in answer_scale_pat.finditer(answer):
        norm_num = normalize_numeric_token(m.group(1))
        ans_unit = _SCALE_WORD_FACTORS.get(m.group(2).lower())
        expected_units = passage_scales.get(norm_num)
        if expected_units and ans_unit and ans_unit not in expected_units:
            mismatched_scales.append(f"{m.group(0)} (expected {'/'.join(sorted(expected_units))})")

    is_ok = num_check.is_verified and unit_check.is_valid and not mismatched_scales
    reasons: list[str] = []
    if not num_check.is_verified:
        reasons.append(f"unverified_numbers={num_check.unverified_numbers}")
    if not unit_check.is_valid:
        reasons.append(f"unscaled_table_numbers={unit_check.unscaled_table_numbers}")
    if mismatched_scales:
        reasons.append(f"mismatched_scale_units={mismatched_scales}")

    return DeterministicGroundingResult(
        is_verified=is_ok,
        number_check_ok=num_check.is_verified,
        unit_check_ok=unit_check.is_valid,
        scale_match_ok=not mismatched_scales,
        unverified_numbers=num_check.unverified_numbers,
        unscaled_table_numbers=unit_check.unscaled_table_numbers,
        mismatched_scale_numbers=mismatched_scales,
        calculated_numbers=list(num_check.calculated_numbers),
        reason="; ".join(reasons) if reasons else None,
    )


def resolve_judge_model(
    judge_model: str | None = None,
    generator_model: str | None = None,
) -> str:
    """Resolve pinned judge model and enforce that it differs from the generator model (§11a)."""
    gen = (generator_model or settings.OPENAI_CHAT_MODEL).strip()
    chosen = (
        judge_model
        or os.environ.get("JUDGE_CHAT_MODEL")
        or settings.JUDGE_CHAT_MODEL
        or settings.FALLBACK_CHAT_MODEL
        or ""
    ).strip()
    if not chosen:
        raise ValueError(
            "Judge model is not configured. Set JUDGE_CHAT_MODEL (must differ from generator model)."
        )
    if chosen == gen:
        raise ValueError(
            f"Judge model '{chosen}' must differ from generator model '{gen}' (§11a)."
        )
    return chosen


def compute_item_hash(question: str, passages: Sequence[str], answer: str) -> str:
    payload = json.dumps(
        {"question": question, "passages": list(passages), "answer": answer},
        sort_keys=True,
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_judge_cache_key(model_id: str, prompt_version: str, item_hash: str) -> str:
    payload = json.dumps(
        {"model_id": model_id, "prompt_version": prompt_version, "item_hash": item_hash},
        sort_keys=True,
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def default_judge_cache_dir() -> Path:
    return Path(__file__).resolve().parent / "results" / "judge_cache"


def _parse_judge_json(raw_text: str) -> dict[str, Any]:
    return parse_json_object(raw_text) or {}


def _load_judge_cache_hit(
    cache_path: Path,
    *,
    chosen_model: str,
    resolved_version: str,
    item_hash: str,
) -> tuple[str, dict[str, Any], bool]:
    """Return cached raw judge response and usage metadata when key and hashes match."""
    if not cache_path.is_file():
        return "", {}, False
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    if (
        cached.get("model_id") == chosen_model
        and cached.get("prompt_version") == resolved_version
        and cached.get("item_hash") == item_hash
    ):
        return str(cached.get("raw_content", "")), dict(cached.get("usage") or {}), True
    return "", {}, False


async def _invoke_judge_and_cache(
    *,
    item_id: str,
    question: str,
    passages: Sequence[str],
    answer: str,
    det: DeterministicGroundingResult,
    chosen_model: str,
    resolved_version: str,
    item_hash: str,
    cache_key: str,
    cache_path: Path,
    system_prompt: str,
    user_template: str,
    is_public_data: bool,
    http_client: httpx.AsyncClient | None,
    use_cache: bool,
    spend_tracker: SpendTracker | None,
    question_spent_usd: float,
) -> tuple[str, int, int]:
    """Enforce spend brake, call the judge LLM, and optionally cache the raw response."""
    if spend_tracker is not None:
        est_judge_cost = spend_tracker.estimate_input_cost(
            chosen_model, sum(len(p) for p in passages)
        )
        spend_tracker.check_before_call(
            estimated_cost_usd=est_judge_cost,
            question_spent_usd=question_spent_usd,
        )

    passages_block = "\n\n".join(
        f"[P{idx}] {text}" for idx, text in enumerate(passages, start=1)
    )
    answer_with_verified_math = answer
    if det.is_verified and det.calculated_numbers:
        calc_notes = "; ".join(c.formula for c in det.calculated_numbers)
        answer_with_verified_math = (
            f"{answer}\n[Deterministic arithmetic pre-check passed: {calc_notes}]"
        )
    user_content = user_template.format(
        question=question,
        passages_block=passages_block,
        answer=answer_with_verified_math,
    )

    ai_msg = await invoke_chat_with_retry(
        chosen_model,
        [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_content),
        ],
        is_public_data=is_public_data,
        http_client=http_client,
        user_agent="Footnote-JudgeEvaluator/1.0",
    )
    raw_content = (
        ai_msg.content if isinstance(ai_msg.content, str) else str(ai_msg.content or "")
    ).strip()
    prompt_tok, comp_tok, usage = extract_usage_counts(ai_msg)

    if use_cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(
                {
                    "cache_key": cache_key,
                    "item_id": item_id,
                    "model_id": chosen_model,
                    "prompt_version": resolved_version,
                    "item_hash": item_hash,
                    "raw_content": raw_content,
                    "usage": usage,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    if spend_tracker is not None:
        spend_tracker.record_usage(chosen_model, prompt_tok, comp_tok)
    return raw_content, prompt_tok, comp_tok


def _score_judge_response(
    *,
    item_id: str,
    chosen_model: str,
    resolved_version: str,
    raw_content: str,
    passages: Sequence[str],
    det: DeterministicGroundingResult,
    from_cache: bool,
    prompt_tok: int,
    comp_tok: int,
) -> JudgeItemResult:
    """Parse raw judge JSON, verify quoted evidence substring, and assemble final result."""
    parsed = _parse_judge_json(raw_content)
    if not parsed:
        return JudgeItemResult(
            item_id=item_id,
            judge_model=chosen_model,
            prompt_version=resolved_version,
            raw_supported=False,
            quote_verified=False,
            effective_supported=False,
            quoted_evidence="",
            relevancy_score=0.0,
            reason="unparseable_judge_response",
            deterministic_ok=det.is_verified,
            short_circuited=False,
            from_cache=from_cache,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
        )

    raw_supported = bool(parsed.get("supported", False))
    quoted_evidence = str(parsed.get("quoted_evidence", "") or "")
    quote_verified = verify_quoted_support(quoted_evidence, list(passages))
    judge_supported = raw_supported and quote_verified
    effective_supported = det.is_verified and judge_supported

    try:
        relevancy = float(parsed.get("relevancy_score", 0.0))
    except (TypeError, ValueError):
        relevancy = 0.0
    relevancy = max(0.0, min(1.0, relevancy))

    reason = str(parsed.get("reason", "") or "")
    if not det.is_verified:
        reason = f"deterministic_reject: {det.reason}"
    elif raw_supported and not quote_verified:
        reason = "unverified_quoted_evidence"

    return JudgeItemResult(
        item_id=item_id,
        judge_model=chosen_model,
        prompt_version=resolved_version,
        raw_supported=raw_supported,
        quote_verified=quote_verified,
        effective_supported=effective_supported,
        quoted_evidence=quoted_evidence,
        relevancy_score=relevancy,
        reason=reason,
        judge_supported=judge_supported,
        deterministic_ok=det.is_verified,
        short_circuited=False,
        from_cache=from_cache,
        prompt_tokens=prompt_tok,
        completion_tokens=comp_tok,
    )


async def evaluate_item_with_judge(
    *,
    item_id: str,
    question: str,
    passages: Sequence[str],
    answer: str,
    is_public_data: bool = True,
    judge_model: str | None = None,
    generator_model: str | None = None,
    prompt_version: str = "v1",
    http_client: httpx.AsyncClient | None = None,
    cache_dir: Path | None = None,
    use_cache: bool = False,
    cache_only: bool = False,
    short_circuit_deterministic: bool = False,
    spend_tracker: SpendTracker | None = None,
    question_spent_usd: float = 0.0,
) -> JudgeItemResult:
    """Evaluate one item with deterministic grounding check, disk cache, spend brake, and quote check."""
    assert_egress_allowed(is_public_data=is_public_data)
    chosen_model = resolve_judge_model(judge_model=judge_model, generator_model=generator_model)
    system_prompt, user_template, resolved_version = load_judge_prompt(version=prompt_version)

    det = check_deterministic_grounding(answer, passages)
    if short_circuit_deterministic and not det.is_verified:
        return JudgeItemResult(
            item_id=item_id,
            judge_model=chosen_model,
            prompt_version=resolved_version,
            raw_supported=False,
            quote_verified=False,
            effective_supported=False,
            quoted_evidence="",
            relevancy_score=0.0,
            reason=f"deterministic_reject: {det.reason}",
            deterministic_ok=False,
            short_circuited=True,
            from_cache=False,
        )

    item_hash = compute_item_hash(question, passages, answer)
    cache_key = compute_judge_cache_key(chosen_model, resolved_version, item_hash)
    cache_path = (cache_dir or default_judge_cache_dir()) / f"{cache_key}.json"

    raw_content = ""
    usage: dict[str, Any] = {}
    from_cache = False
    if use_cache or cache_only:
        raw_content, usage, from_cache = _load_judge_cache_hit(
            cache_path,
            chosen_model=chosen_model,
            resolved_version=resolved_version,
            item_hash=item_hash,
        )

    if from_cache:
        prompt_tok = int(usage.get("prompt_tokens", 0))
        comp_tok = int(usage.get("completion_tokens", 0))
    else:
        if cache_only:
            raise FileNotFoundError(
                f"Cache miss in cache_only mode for {item_id} (key={cache_key[:12]})"
            )
        raw_content, prompt_tok, comp_tok = await _invoke_judge_and_cache(
            item_id=item_id,
            question=question,
            passages=passages,
            answer=answer,
            det=det,
            chosen_model=chosen_model,
            resolved_version=resolved_version,
            item_hash=item_hash,
            cache_key=cache_key,
            cache_path=cache_path,
            system_prompt=system_prompt,
            user_template=user_template,
            is_public_data=is_public_data,
            http_client=http_client,
            use_cache=use_cache,
            spend_tracker=spend_tracker,
            question_spent_usd=question_spent_usd,
        )

    return _score_judge_response(
        item_id=item_id,
        chosen_model=chosen_model,
        resolved_version=resolved_version,
        raw_content=raw_content,
        passages=passages,
        det=det,
        from_cache=from_cache,
        prompt_tok=prompt_tok,
        comp_tok=comp_tok,
    )


def validate_judge_on_planted_set(
    items: Sequence[PlantedJudgeItem],
    results: Sequence[JudgeItemResult],
    *,
    false_pass_max: float = JUDGE_FALSE_PASS_MAX,
    false_fail_max: float = JUDGE_FALSE_FAIL_MAX,
    min_agreement: float = JUDGE_MIN_AGREEMENT,
    dataset_label: str = "dev set, tuned",
    mode: str = "pipeline",
) -> JudgeValidationSummary:
    """Measure false-pass, false-fail, agreement, quote verification, and Wilson 95% CIs (§11a).

    Args:
        mode: 'pipeline' evaluates deterministic + LLM judge (`effective_supported`);
              'judge_only' evaluates pure LLM judge + quote verifier (`raw_supported and quote_verified`).
    """
    if mode not in ("pipeline", "judge_only"):
        raise ValueError(f"Unknown validation mode '{mode}'; expected 'pipeline' or 'judge_only'")

    result_by_id = {r.item_id: r for r in results}
    if len(result_by_id) != len(items):
        missing = [it.item_id for it in items if it.item_id not in result_by_id]
        raise ValueError(f"Missing judge results for planted items: {missing}")

    def _is_supported(r: JudgeItemResult) -> bool:
        if mode == "judge_only":
            return r.raw_supported and r.quote_verified
        return r.effective_supported

    planted_errors = [it for it in items if it.human_label == "fail"]
    known_goods = [it for it in items if it.human_label == "pass"]

    false_passes = sum(
        1 for it in planted_errors if _is_supported(result_by_id[it.item_id])
    )
    false_fails = sum(
        1 for it in known_goods if not _is_supported(result_by_id[it.item_id])
    )

    agreements = sum(
        1
        for it in items
        if (_is_supported(result_by_id[it.item_id]) and it.human_label == "pass")
        or (not _is_supported(result_by_id[it.item_id]) and it.human_label == "fail")
    )

    raw_supported_items = [r for r in results if r.raw_supported and not r.short_circuited]
    quote_verified_rate = (
        sum(1 for r in raw_supported_items if r.quote_verified) / len(raw_supported_items)
        if raw_supported_items
        else 1.0
    )

    false_pass_rate = (false_passes / len(planted_errors)) if planted_errors else 0.0
    false_fail_rate = (false_fails / len(known_goods)) if known_goods else 0.0
    agreement_rate = (agreements / len(items)) if items else 0.0

    false_pass_ci = wilson_interval(false_passes, len(planted_errors))
    false_fail_ci = wilson_interval(false_fails, len(known_goods))
    agreement_ci = wilson_interval(agreements, len(items))

    failures: list[str] = []
    if false_pass_rate > false_pass_max:
        failures.append(
            f"false_pass_rate {false_pass_rate:.3f} exceeds max {false_pass_max:.3f}"
        )
    if false_fail_rate > false_fail_max:
        failures.append(
            f"false_fail_rate {false_fail_rate:.3f} exceeds max {false_fail_max:.3f}"
        )
    if agreement_rate < min_agreement:
        failures.append(
            f"agreement_rate {agreement_rate:.3f} below min {min_agreement:.3f}"
        )

    return JudgeValidationSummary(
        total_items=len(items),
        planted_error_count=len(planted_errors),
        known_good_count=len(known_goods),
        false_passes=false_passes,
        false_fails=false_fails,
        false_pass_rate=false_pass_rate,
        false_fail_rate=false_fail_rate,
        agreement_rate=agreement_rate,
        quote_verified_rate=quote_verified_rate,
        gate_passed=len(failures) == 0,
        false_pass_ci=false_pass_ci,
        false_fail_ci=false_fail_ci,
        agreement_ci=agreement_ci,
        short_circuited_count=sum(1 for r in results if r.short_circuited),
        cached_hits=sum(1 for r in results if r.from_cache),
        dataset_label=dataset_label,
        failures=failures,
    )


def evaluate_golden_gate(
    *,
    faithfulness: float | None,
    answer_relevancy: float | None = None,
    numeric_exactness: float | None = None,
    citation_correctness: float | None = None,
    not_in_corpus_rate: float | None = None,
    coverage_leaks: int = 0,
    judge_summary: JudgeValidationSummary | None = None,
    thresholds: dict[str, float] | None = None,
) -> GateCheckResult:
    """Evaluate §11/§11a CI gate thresholds and fail loudly on any breach."""
    eff = dict(GATE_THRESHOLDS)
    if thresholds:
        eff.update(thresholds)

    failures: list[str] = []

    if faithfulness is None:
        failures.append("faithfulness is missing")
    elif faithfulness < eff["faithfulness"]:
        failures.append(
            f"faithfulness {faithfulness:.3f} < gate {eff['faithfulness']:.3f}"
        )

    if answer_relevancy is not None and answer_relevancy < eff["answer_relevancy"]:
        failures.append(
            f"answer_relevancy {answer_relevancy:.3f} < gate {eff['answer_relevancy']:.3f}"
        )

    if numeric_exactness is not None and numeric_exactness < eff["numeric_exactness"]:
        failures.append(
            f"numeric_exactness {numeric_exactness:.3f} < gate {eff['numeric_exactness']:.3f}"
        )

    if citation_correctness is not None and citation_correctness < eff["citation_correctness"]:
        failures.append(
            f"citation_correctness {citation_correctness:.3f} < gate {eff['citation_correctness']:.3f}"
        )

    if not_in_corpus_rate is not None and not_in_corpus_rate < eff["not_in_corpus"]:
        failures.append(
            f"not_in_corpus {not_in_corpus_rate:.3f} < gate {eff['not_in_corpus']:.3f}"
        )

    if coverage_leaks > int(eff["coverage_leaks"]):
        failures.append(
            f"coverage_leaks {coverage_leaks} > gate {int(eff['coverage_leaks'])}"
        )

    if judge_summary is not None and not judge_summary.gate_passed:
        failures.extend(f"judge_calibration: {msg}" for msg in judge_summary.failures)

    return GateCheckResult(passed=len(failures) == 0, failures=failures)


async def run_planted_calibration(
    *,
    judge_model: str | None = None,
    generator_model: str | None = None,
    prompt_version: str = "v1",
    split: str = "dev",
    item_ids: Sequence[str] | None = None,
    max_items: int | None = None,
    dataset_path: Path | None = None,
    http_client: httpx.AsyncClient | None = None,
    cache_dir: Path | None = None,
    use_cache: bool = True,
    cache_only: bool = False,
    short_circuit_deterministic: bool = True,
    max_spend_usd: float = DEFAULT_MAX_SPEND_USD,
) -> tuple[JudgeValidationSummary, list[JudgeItemResult], SpendTracker]:
    """Run deterministic check + cached/live judge calibration with hard spend brake."""
    items = load_judge_planted_dataset(dataset_path, split=split)
    if item_ids:
        wanted = set(item_ids)
        items = [it for it in items if it.item_id in wanted]
    if max_items is not None:
        items = items[:max_items]

    tracker = SpendTracker(max_spend_usd=max_spend_usd)
    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=settings.GENERATION_TIMEOUT_SECONDS)
    results: list[JudgeItemResult] = []
    try:
        for idx, it in enumerate(items, 1):
            print(f"[{idx}/{len(items)}] Judging {it.item_id} ({it.error_category})...", flush=True)
            res = await evaluate_item_with_judge(
                item_id=it.item_id,
                question=it.question,
                passages=it.passages,
                answer=it.answer,
                is_public_data=True,
                judge_model=judge_model,
                generator_model=generator_model,
                prompt_version=prompt_version,
                http_client=client,
                cache_dir=cache_dir,
                use_cache=use_cache,
                cache_only=cache_only,
                short_circuit_deterministic=short_circuit_deterministic,
                spend_tracker=tracker,
            )
            results.append(res)
    finally:
        if own_client:
            await client.aclose()

    dataset_label = (
        "held-out, authored after dev failure analysis"
        if split == "heldout"
        else "dev set, tuned"
    )
    summary = validate_judge_on_planted_set(
        items,
        results,
        dataset_label=dataset_label,
        mode="judge_only" if not short_circuit_deterministic else "pipeline",
    )
    return summary, results, tracker


def _fmt_rate_ci(num: int, den: int, ci: tuple[float, float], *, max_upper: float | None = None) -> str:
    if den == 0:
        return "0/0 (n/a)"
    base = f"{num}/{den} = {num / den * 100:.1f}% (95% CI {ci[0] * 100:.1f}%-{ci[1] * 100:.1f}%)"
    if max_upper is not None and ci[1] > max_upper:
        return f"{base} — not demonstrated (95% CI upper bound > {max_upper * 100:.0f}%)"
    return base


def _print_summary_block(label: str, summary: JudgeValidationSummary) -> None:
    print(f"\n--- {label} ({summary.dataset_label}) ---")
    print(
        f"Total / Errors / Valid:  {summary.total_items} / {summary.planted_error_count} / {summary.known_good_count}"
    )
    print(
        f"False passes:            {_fmt_rate_ci(summary.false_passes, summary.planted_error_count, summary.false_pass_ci, max_upper=JUDGE_FALSE_PASS_MAX)}"
    )
    print(
        f"False fails:             {_fmt_rate_ci(summary.false_fails, summary.known_good_count, summary.false_fail_ci, max_upper=JUDGE_FALSE_FAIL_MAX)}"
    )
    agreements = round(summary.agreement_rate * summary.total_items)
    print(
        f"Agreement rate:          {_fmt_rate_ci(agreements, summary.total_items, summary.agreement_ci)}"
    )
    print(f"Quote verified rate:     {summary.quote_verified_rate * 100:.1f}%")
    print(f"Gate passed:             {summary.gate_passed}")
    if summary.failures:
        print(f"Gate failures:           {'; '.join(summary.failures)}")


def _build_calibration_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Footnote Judge Calibration Runner (§11a)")
    parser.add_argument("--judge-model", type=str, default=None, help="Judge model ID override")
    parser.add_argument(
        "--prompt-version", type=str, default="v1", help="Judge prompt version (default: v1)"
    )
    parser.add_argument(
        "--split",
        choices=["dev", "heldout"],
        default="dev",
        help="Calibration dataset split: dev (judge_planted.jsonl) or heldout (judge_planted_heldout.jsonl)",
    )
    parser.add_argument(
        "--ids",
        type=str,
        default=None,
        help="Optional comma-separated item IDs for targeted pilot check (e.g. JP12,JP14,JP20)",
    )
    parser.add_argument("--limit", type=int, default=None, help="Optional cap on items")
    parser.add_argument(
        "--max-spend",
        type=float,
        default=DEFAULT_MAX_SPEND_USD,
        help=f"Hard actual-usage spend cap in USD (default: {DEFAULT_MAX_SPEND_USD})",
    )
    parser.add_argument(
        "--no-short-circuit",
        action="store_true",
        help="Send all items to the LLM judge so Judge-only AND Pipeline metrics are both measured honestly",
    )
    parser.add_argument("--no-cache", action="store_true", help="Disable raw judge output disk cache")
    parser.add_argument(
        "--cache-only",
        action="store_true",
        help="Recompute metrics offline from cached judge outputs only ($0.00 spend)",
    )
    return parser


def _serialize_calibration_summary(
    summary: JudgeValidationSummary, *, include_eval_counts: bool = False
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "total_items": summary.total_items,
        "false_passes": summary.false_passes,
        "false_fails": summary.false_fails,
        "false_pass_rate": summary.false_pass_rate,
        "false_pass_ci_95": list(summary.false_pass_ci),
        "false_fail_rate": summary.false_fail_rate,
        "false_fail_ci_95": list(summary.false_fail_ci),
        "agreement_rate": summary.agreement_rate,
        "agreement_ci_95": list(summary.agreement_ci),
        "quote_verified_rate": summary.quote_verified_rate,
    }
    if include_eval_counts:
        payload["short_circuited_count"] = summary.short_circuited_count
        payload["cached_hits"] = summary.cached_hits
    payload["gate_passed"] = summary.gate_passed
    payload["failures"] = summary.failures
    return payload


def _save_calibration_report(
    *,
    args: argparse.Namespace,
    resolved: str,
    dataset_label: str,
    tracker: SpendTracker,
    total_prompt: int,
    total_comp: int,
    judge_only_summary: JudgeValidationSummary | None,
    pipeline_summary: JudgeValidationSummary,
    results: Sequence[JudgeItemResult],
    items_by_id: dict[str, PlantedJudgeItem],
) -> Path:
    results_dir = Path(__file__).resolve().parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
    out_path = results_dir / f"judge_calibration_{args.split}_{args.prompt_version}_{ts}.json"
    out_path.write_text(
        json.dumps(
            {
                "timestamp": ts,
                "judge_model": resolved,
                "prompt_version": args.prompt_version,
                "split": args.split,
                "dataset_label": dataset_label,
                "short_circuit_deterministic": not args.no_short_circuit,
                "live_api_calls": tracker.api_calls,
                "live_estimated_spend_usd": round(tracker.actual_cost_usd, 6),
                "total_prompt_tokens": total_prompt,
                "total_completion_tokens": total_comp,
                "judge_only": (
                    _serialize_calibration_summary(judge_only_summary)
                    if judge_only_summary is not None
                    else None
                ),
                "pipeline": _serialize_calibration_summary(
                    pipeline_summary, include_eval_counts=True
                ),
                "items": [
                    {
                        "id": r.item_id,
                        "human_label": items_by_id[r.item_id].human_label,
                        "error_category": items_by_id[r.item_id].error_category,
                        "deterministic_ok": r.deterministic_ok,
                        "short_circuited": r.short_circuited,
                        "raw_supported": r.raw_supported,
                        "quote_verified": r.quote_verified,
                        "judge_only_supported": (r.raw_supported and r.quote_verified),
                        "pipeline_supported": r.effective_supported,
                        "prompt_tokens": r.prompt_tokens,
                        "completion_tokens": r.completion_tokens,
                        "reason": r.reason,
                    }
                    for r in results
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return out_path


async def _cli_main() -> int:
    args = _build_calibration_parser().parse_args()
    resolved = resolve_judge_model(judge_model=args.judge_model)
    id_list = [s.strip() for s in args.ids.split(",") if s.strip()] if args.ids else None

    primary_summary, results, tracker = await run_planted_calibration(
        judge_model=resolved,
        prompt_version=args.prompt_version,
        split=args.split,
        item_ids=id_list,
        max_items=args.limit,
        use_cache=not args.no_cache,
        cache_only=args.cache_only,
        short_circuit_deterministic=not args.no_short_circuit,
        max_spend_usd=args.max_spend,
    )

    items_eval = load_judge_planted_dataset(split=args.split)
    if id_list:
        wanted = set(id_list)
        items_eval = [it for it in items_eval if it.item_id in wanted]
    if args.limit is not None:
        items_eval = items_eval[: args.limit]
    items_by_id = {it.item_id: it for it in items_eval}

    pipeline_summary = validate_judge_on_planted_set(
        items_eval,
        results,
        dataset_label=primary_summary.dataset_label,
        mode="pipeline",
    )
    judge_only_summary = primary_summary if args.no_short_circuit else None

    total_prompt = sum(r.prompt_tokens for r in results)
    total_comp = sum(r.completion_tokens for r in results)

    print("\n" + "=" * 78)
    print(
        f"JUDGE CALIBRATION REPORT ({resolved}, prompt={args.prompt_version}, {primary_summary.dataset_label})"
    )
    print("=" * 78)
    print(
        f"Live API calls / Spend:  {tracker.api_calls} calls | prompt={total_prompt}, completion={total_comp} | "
        f"est_spend=${tracker.actual_cost_usd:.5f} (cap=${tracker.max_spend_usd:.2f})"
    )
    print(f"Short-circuited (det.):  {pipeline_summary.short_circuited_count} | Cache hits: {pipeline_summary.cached_hits}")

    if judge_only_summary is not None:
        _print_summary_block("JUDGE-ONLY (LLM + quote verifier)", judge_only_summary)
    _print_summary_block("PIPELINE (deterministic + LLM + quote verifier)", pipeline_summary)

    print("\nPer-item summary (no passage text logged):")
    for r in results:
        it = items_by_id[r.item_id]
        j_ok = r.raw_supported and r.quote_verified
        if args.ids or (j_ok != (it.human_label == "pass")) or (r.effective_supported != (it.human_label == "pass")):
            print(
                f"  - {r.item_id} (human={it.human_label}, cat={it.error_category}): "
                f"det_ok={r.deterministic_ok}, raw={r.raw_supported}, quote_ok={r.quote_verified}, "
                f"judge_only={j_ok}, pipeline={r.effective_supported}, cached={r.from_cache}, "
                f"tok={r.prompt_tokens}+{r.completion_tokens}, reason={r.reason}"
            )

    out_path = _save_calibration_report(
        args=args,
        resolved=resolved,
        dataset_label=primary_summary.dataset_label,
        tracker=tracker,
        total_prompt=total_prompt,
        total_comp=total_comp,
        judge_only_summary=judge_only_summary,
        pipeline_summary=pipeline_summary,
        results=results,
        items_by_id=items_by_id,
    )
    print(f"Saved sanitized report: {out_path}")
    gate_target = judge_only_summary if judge_only_summary is not None else pipeline_summary
    return 0 if gate_target.gate_passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_cli_main()))
