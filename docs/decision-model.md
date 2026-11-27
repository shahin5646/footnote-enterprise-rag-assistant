# Model Decision & Deprecation Audit: Footnote

**Owner:** Driftwood Capital / Lead Architecture  
**Date:** 2026-11-22  
**Ref:** `docs/todo.md`, `docs/architecture.md` §8b, `docs/industry-plan.md`  

---

## 1. Candidate Models Considered

Optional third-party `OPENAI_BASE_URL` overrides are permitted strictly for public SEC data via `assert_egress_allowed`.

> **Official Deprecation Notice Policy (`platform.openai.com/docs/deprecations`):**  
> OpenAI's official page states: *"The following models have been deprecated. Please migrate to the recommended replacement before the shutdown date."*  
> Because the active models (`gpt-5.4-mini`, `gpt-5.4-nano`, `gpt-5.2`) currently show no shutdown row on the deprecations page, absence of a notice cannot be presumed as verified permanence. In accordance with project policy, all rows are classified **UNVERIFIED** pending manual confirmation on `platform.openai.com/docs/deprecations`. Search engine snippets are never accepted as proof.

| Model ID | Snapshot ID | Provider / Owner | Est. List Pricing (per 1M tokens) | Retirement Date | Official Replacement | Verification Status |
|---|---|---|---|---|---|---|
| `gpt-5.4-mini` | `gpt-5.4-mini-2026-03-17` | OpenAI | $0.75 in / $4.50 out | None announced (active) | N/A | **UNVERIFIED (User manual inspection required)** |
| `gpt-5.4-nano` | `gpt-5.4-nano-2026-03-17` | OpenAI | UNKNOWN | None announced (active) | N/A | **UNVERIFIED (User manual inspection required)** |
| `gpt-5.2` | `gpt-5.2-2025-12-11` | OpenAI | UNKNOWN | None announced (active) | N/A | **UNVERIFIED (User manual inspection required)** |
| `gpt-5.1` | `gpt-5.1-2025-11-13` | OpenAI | UNKNOWN | April 1, 2027 (reported) | `gpt-5.2` (reported) | **UNVERIFIED** |
| `gpt-5-mini` | `gpt-5-mini-2025-08-07` | OpenAI | UNKNOWN | Dec 11, 2026 (reported) | Conflicted | **UNVERIFIED (Retiring soon)** |
| `gpt-4.1-mini` | `gpt-4.1-mini-2025-04-14` | OpenAI | UNKNOWN | Jan 14, 2027 (reported) | `gpt-5-mini` (reported) | **UNVERIFIED (Retiring within 6 months)** |
| `gpt-4o-mini` | `gpt-4o-mini-2024-07-18` | OpenAI | $0.15 in / $0.60 out | Jan 14, 2027 (reported) | `gpt-5-mini` (reported) | **UNVERIFIED (Retiring within 2 months)** |

---

## 2. Model Selection Decision

### Primary Generation Model: `gpt-5.4-mini-2026-03-17`
- **Owner:** OpenAI (any third-party `OPENAI_BASE_URL` override is gated for public SEC data only via `assert_egress_allowed`).
- **Configured Rate Estimate:** **$0.75 input / $4.50 output per 1M tokens** (assumed for budget brake).
- **Retirement Date:** None announced (UNVERIFIED: subject to user manual verification).
- **Reasoning Effort:** Configured to `low`. Max completion tokens: `3000`.
- **Egress Requirement:** Guaranteed via `assert_egress_allowed(is_public_data=True)`.

### Fallback Generation Model: None (Fail Closed)
- **Status:** **None (Fail Closed)**. Do not default or pin to an unvalidated model.
- **Evaluation Findings on G01:**
  - `gpt-5.4-nano-2026-03-17` (`reasoning_tokens: 0`): **FAILED** unit check and golden facts check by omitting "million" on raw table numbers (`$209,586` instead of `$209,586 million`).
  - `gpt-5.2-2025-12-11` / `gpt-5.2` (`reasoning_tokens: 0`): Also **FAILED** unit check by omitting "million", though successfully verified calculated change (`$8,403`).
- **Two Proposed Options for Validated Fallback:**
  - **Option A (Model-side):** Evaluate candidate models across the 20 dev questions to find one that reliably preserves table scale units.
  - **Option B (Code-side Annotation):** Implement code-side unit annotation in the retrieval context / post-processor so scale units are deterministically attached from chunk metadata (`metadata["units"]`) and never depend on model compliance.
- **Selection Decision Rule:**
  The fallback model will NOT be chosen based on one question. The choice will be evaluated and decided using the **M0.9 eval runner across the 20 dev questions only**. The 10 held-out questions will NEVER be used for model or prompt tuning.
- **Runtime Default:** `FALLBACK_CHAT_MODEL = None` (fail closed: generation raises an error rather than routing to an unvalidated model).

### Judge Model: `gpt-5.4-nano-2026-03-17` (`judge.v2.yaml`)
- **Status:** **Calibrated & Selected for Public-Data Evals** (`gpt-5.4-nano-2026-03-17` differs from generator `gpt-5.4-mini-2026-03-17` per `architecture.md` §11a). Fallback to `gpt-5.2-2025-12-11` was unnecessary because `gpt-5.4-nano` cleared all fixed gates (`<= 10.0%` FP/FN, `>= 80.0%` agreement) on both sets.
- **Pricing Status:** Spend-brake tracking uses published OpenAI standard rates (`$0.20 in / $1.25 out` per 1M tokens) in `evals/judge.py`.
- **Calibration Results (`prompt=v2`, `--no-short-circuit`, 2026-11-25):**
  - **Dev set, tuned (`backend/evals/judge_planted.jsonl`, `n=50`: 34 errors / 16 valid):**
    - Judge-only: False pass `2/34 = 5.9%` (95% CI `1.6%–19.1%`), False fail `0/16 = 0.0%` (95% CI `0.0%–19.4%`), Agreement `48/50 = 96.0%` (95% CI `86.5%–98.9%`), Quote-verified `100.0%`.
    - Pipeline (deterministic + LLM + quote): False pass `0/34 = 0.0%` (95% CI `0.0%–10.2%`), False fail `0/16 = 0.0%` (95% CI `0.0%–19.4%`), Agreement `50/50 = 100.0%` (95% CI `92.9%–100.0%`).
  - **Held-out, authored after dev failure analysis (`backend/evals/judge_planted_heldout.jsonl`, `n=24`: 16 errors / 8 valid — headline):**
    - Judge-only: False pass `1/16 = 6.2%` (95% CI `1.1%–28.3%`), False fail `0/8 = 0.0%` (95% CI `0.0%–32.4%`), Agreement `23/24 = 95.8%` (95% CI `79.8%–99.3%`), Quote-verified `100.0%`.
    - Pipeline (deterministic + LLM + quote): False pass `0/16 = 0.0%` (95% CI `0.0%–19.4%`), False fail `0/8 = 0.0%` (95% CI `0.0%–32.4%`), Agreement `24/24 = 100.0%` (95% CI `86.2%–100.0%`).
