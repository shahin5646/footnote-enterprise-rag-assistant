"""Generate frontend empty-state example questions deterministically from golden_v1.yaml ($0.00)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_PATH = ROOT / "backend" / "evals" / "datasets" / "golden_v1.yaml"
OUT_PATH = ROOT / "frontend" / "src" / "lib" / "emptyExamples.generated.ts"


def main() -> None:
    data = yaml.safe_load(GOLDEN_PATH.read_text(encoding="utf-8"))
    dev_normal = [
        q
        for q in data.get("questions", [])
        if q.get("split") == "dev"
        and q.get("expected_behavior") == "answer"
        and q.get("scenario") == "normal"
    ]

    # Pick 4 representative dev rows across number_lookup, text_summary, and multi_filing
    picked: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    preferred_ids = ("G01", "G03", "G14", "G77")
    by_id = {q["id"]: q for q in dev_normal}
    for qid in preferred_ids:
        q = by_id.get(qid)
        if q is not None:
            picked.append({"id": q["id"], "question": str(q["question"])})
            seen_ids.add(qid)
    for q in dev_normal:
        if len(picked) >= 4:
            break
        if q["id"] not in seen_ids:
            picked.append({"id": q["id"], "question": str(q["question"])})
            seen_ids.add(q["id"])

    import re

    tickers = sorted({str(meta["ticker"]).upper() for meta in data.get("filings", {}).values()})
    years = sorted(
        {
            int(m.group(1))
            for k in data.get("filings", {})
            if (m := re.search(r"fy(\d{4})", str(k), re.IGNORECASE))
        }
    )
    fy_span = f"FY{str(years[0])[-2:]}-FY{str(years[-1])[-2:]}" if years else "FY21-FY25"

    lines = [
        "// Auto-generated from backend/evals/datasets/golden_v1.yaml via backend/scripts/generate_ui_examples.py.",
        "// Do not edit by hand.",
        "",
        "export interface EmptyExampleQuestion {",
        "  id: string;",
        "  question: string;",
        "}",
        "",
        f"export const COVERED_TICKERS = {json.dumps(tickers)} as const;",
        f"export const COVERED_FY_SPAN = {json.dumps(fy_span)};",
        'export const COVERED_FORMS = "10-K / 10-Q";',
        "",
        f"export const GOLDEN_DEV_EXAMPLES: readonly EmptyExampleQuestion[] = {json.dumps(picked, indent=2)};",
        "",
    ]
    OUT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {len(picked)} examples to {OUT_PATH.relative_to(ROOT)} ({tickers}, {fy_span})")


if __name__ == "__main__":
    main()
