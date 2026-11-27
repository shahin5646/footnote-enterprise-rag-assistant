"""Numeric claim grounding verification.

Non-negotiable rule (Rule 3 & Rule 5): Numbers are exact and every number
in the generated answer must appear in a cited passage.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.chunks import chunk_metadata, chunk_prop


@dataclass(frozen=True)
class ComputedFact:
    """Deterministic computed comparison/change fact derived from grounded passage numbers."""

    label: str
    ticker: str
    tag_a: str
    tag_b: str
    value_a_str: str
    value_b_str: str
    unit: str
    diff_str: str
    pct_change_str: str
    diff_formula: str
    pct_formula: str
    summary_line: str
    fiscal_year_a: int | None = None
    fiscal_year_b: int | None = None


@dataclass(frozen=True)
class CalculatedNumber:
    """A computed number derived mathematically from grounded passage inputs."""

    value: str
    formula: str
    input_values: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class NumberCheckResult:
    """Outcome of verifying answer numbers against cited passage text."""

    is_verified: bool
    answer_numbers: list[str] = field(default_factory=list)
    grounded_numbers: list[str] = field(default_factory=list)
    calculated_numbers: list[CalculatedNumber] = field(default_factory=list)
    unverified_numbers: list[str] = field(default_factory=list)


ROUNDING_TOLERANCE = 0.01  # Absolute arithmetic tolerance for derived formulas (|a - b| == val)

SCALE_MULTIPLIERS = {
    "thousand": 1_000.0,
    "thousands": 1_000.0,
    "million": 1_000_000.0,
    "millions": 1_000_000.0,
    "billion": 1_000_000_000.0,
    "billions": 1_000_000_000.0,
    "trillion": 1_000_000_000_000.0,
    "trillions": 1_000_000_000_000.0,
}


def get_number_precision_tolerance(num_str: str, scale_multiplier: float) -> float:
    """Compute half-step precision tolerance tied to the stated number of decimal places.

    For example, for 383.3 billion:
      decimal places = 1
      step = 10^-1 * 10^9 = 10^8 (0.1 billion)
      tolerance = step / 2 = 5 * 10^7 (+/- 0.05 billion)
    For 383 billion (0 decimals):
      tolerance = 0.5 * 10^9 (+/- 0.5 billion)
    """
    clean = normalize_numeric_token(num_str)
    if "." in clean:
        dec_places = len(clean.split(".")[1])
    else:
        dec_places = 0
    step = (10.0 ** (-dec_places)) * scale_multiplier
    return step / 2.0


_SCALE_WITH_SINGULAR_UNIT_RE = re.compile(
    r"\$?(\d+(?:,\d{3})*(?:\.\d+)?)\s*(trillion|billion|million|thousand)s?\b",
    re.IGNORECASE,
)
_SCALE_WITH_UNIT_RE = re.compile(
    r"\$?(\d+(?:,\d{3})*(?:\.\d+)?)\s*(trillions?|billions?|millions?|thousands?)\b",
    re.IGNORECASE,
)
_TABLE_UNIT_HEADER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("million", re.compile(r"\(in millions\)|\[Table Units:.*million", re.IGNORECASE)),
    ("billion", re.compile(r"\(in billions\)|\[Table Units:.*billion", re.IGNORECASE)),
    ("thousand", re.compile(r"\(in thousands\)|\[Table Units:.*thousand", re.IGNORECASE)),
)


def extract_scaled_passage_values(passages: list[str]) -> list[float]:
    """Extract numeric values from passages scaled to their base unit (dollars)."""
    values: list[float] = []
    for p in passages:
        # 1. Match numbers with explicit scale word in text (e.g. "$383,285 million")
        for m in _SCALE_WITH_SINGULAR_UNIT_RE.finditer(p):
            n_str, unit = m.group(1), m.group(2).lower()
            mult = SCALE_MULTIPLIERS.get(unit, 1.0)
            try:
                val = float(normalize_numeric_token(n_str)) * mult
                values.append(val)
            except ValueError:
                continue

        # 2. Check chunk-level table unit declaration (e.g. (In millions) or [Table Units: ...])
        p_mult = None
        if re.search(r"\(in millions\)|\[Table Units:.*million", p, re.IGNORECASE):
            p_mult = 1_000_000.0
        elif re.search(r"\(in thousands\)|\[Table Units:.*thousand", p, re.IGNORECASE):
            p_mult = 1_000.0
        elif re.search(r"\(in billions\)|\[Table Units:.*billion", p, re.IGNORECASE):
            p_mult = 1_000_000_000.0

        if p_mult:
            for n_str in extract_numbers(p):
                try:
                    val = float(normalize_numeric_token(n_str)) * p_mult
                    values.append(val)
                except ValueError:
                    continue

    return values


def extract_numbers(text: str) -> list[str]:
    """Extract numeric expressions (currency, percentages, decimals, integers, negative parenthesized) from text."""
    # Matches patterns like $209,586, 209,586, 4%, 2025, $11,205.50, (76,845), ( 76,845 ), ($15,413)
    pattern = r"\(\s*\$?\d+(?:,\d{3})*(?:\.\d+)?%?\s*\)|\$?\b\d+(?:,\d{3})*(?:\.\d+)?%?"
    raw_matches = re.findall(pattern, text)

    results: list[str] = []
    for m in raw_matches:
        cleaned = m.strip()
        if cleaned and any(c.isdigit() for c in cleaned):
            results.append(cleaned)
    return results


def normalize_numeric_token(token: str) -> str:
    """Normalize a number token by stripping currency, percentage, commas, and parentheses."""
    return re.sub(r"[^\d\.]", "", token)


_SCALE_UNIT_FACTORS: dict[str, str] = {
    "thousand": "thousand",
    "thousands": "thousand",
    "million": "million",
    "millions": "million",
    "billion": "billion",
    "billions": "billion",
    "trillion": "trillion",
    "trillions": "trillion",
}

_COMPUTED_CLAUSE_PATTERN = re.compile(
    r"\(\s*computed\s*:\s*((?:[^()]|\([^()]*\))+)\s*\)",
    re.IGNORECASE,
)


def is_year_digits(norm: str) -> bool:
    """Return True when a stripped numeric token is a 4-digit year in 1990..2040."""
    return norm.isdigit() and len(norm) == 4 and 1990 <= int(norm) <= 2040


def is_year_token(num_tok: str, norm: str) -> bool:
    """Return True for bare 4-digit year tokens without currency or percentage signs."""
    return "$" not in num_tok and "%" not in num_tok and is_year_digits(norm)


def _is_only_page_number(norm: str, passages: Sequence[str]) -> bool:
    """Return True if norm appears in cited passages exclusively as a page reference."""
    if not norm or not norm.isdigit() or len(norm) > 3:
        return False
    found_non_page = False
    for p in passages:
        stripped = re.sub(r"\b(?:p\.|page)\s*" + re.escape(norm) + r"\b", " ", p, flags=re.IGNORECASE)
        stripped = re.sub(r"\[P\d+\]", " ", stripped)
        if any(normalize_numeric_token(t) == norm for t in extract_numbers(stripped)):
            found_non_page = True
            break
    return not found_non_page


def extract_scale_map(
    passages: Sequence[str],
    *,
    ignore_currency_years: bool = False,
) -> dict[str, set[str]]:
    """Map normalized numeric tokens to explicit unit scales from inline text or table headers."""
    scales: dict[str, set[str]] = {}
    for p in passages:
        default_unit: str | None = None
        for unit_name, hdr_re in _TABLE_UNIT_HEADER_PATTERNS:
            if hdr_re.search(p):
                default_unit = unit_name
                break

        for m in _SCALE_WITH_UNIT_RE.finditer(p):
            norm = normalize_numeric_token(m.group(1))
            unit = _SCALE_UNIT_FACTORS.get(m.group(2).lower())
            if norm and unit:
                scales.setdefault(norm, set()).add(unit)

        if default_unit:
            for tok in extract_numbers(p):
                if "%" in tok:
                    continue
                norm = normalize_numeric_token(tok)
                skip_year = is_year_digits(norm) if ignore_currency_years else is_year_token(tok, norm)
                if skip_year:
                    continue
                if "$" in tok or "," in tok or (norm.isdigit() and int(norm) > 100):
                    scales.setdefault(norm, set()).add(default_unit)
    return scales


_CLAUSE_NUM_TOK_RE = r"\$?\d+(?:,\d{3})*(?:\.\d+)?"
_DIFF_CLAUSE_RE = re.compile(rf"^\s*({_CLAUSE_NUM_TOK_RE})\s*-\s*({_CLAUSE_NUM_TOK_RE})\s*$")
_ABS_DIFF_CLAUSE_RE = re.compile(rf"^\s*\|\s*({_CLAUSE_NUM_TOK_RE})\s*-\s*({_CLAUSE_NUM_TOK_RE})\s*\|\s*$")
_SUM_CLAUSE_RE = re.compile(rf"^\s*({_CLAUSE_NUM_TOK_RE})\s*\+\s*({_CLAUSE_NUM_TOK_RE})\s*$")
_PCT_CLAUSE_RE = re.compile(
    rf"^\s*\(?\s*\(?\s*({_CLAUSE_NUM_TOK_RE})\s*-\s*({_CLAUSE_NUM_TOK_RE})\s*\)?\s*/\s*({_CLAUSE_NUM_TOK_RE})\s*\)?"
    rf"(?:\s*\*\s*100%?)?\s*$"
)
_RHS_CLAUSE_RE = re.compile(r"^\s*([+-]?\s*\$?\d+(?:,\d{3})*(?:\.\d+)?%?)\s*$")


def _parse_computed_clause_lhs(lhs: str) -> tuple[str, str, str, str] | None:
    """Parse left-hand side of '(computed: ...)' into (op_kind, tok_a, tok_b, tok_denom)."""
    if m := _DIFF_CLAUSE_RE.match(lhs):
        return "diff", m.group(1), m.group(2), ""
    if m := _ABS_DIFF_CLAUSE_RE.match(lhs):
        return "abs_diff", m.group(1), m.group(2), ""
    if m := _SUM_CLAUSE_RE.match(lhs):
        return "sum", m.group(1), m.group(2), ""
    if m := _PCT_CLAUSE_RE.match(lhs):
        return "pct", m.group(1), m.group(2), m.group(3)
    return None


def _evaluate_computed_clause_op(
    op_kind: str, val_a: float, val_b: float, res_signed: float, res_norm: str
) -> bool:
    """Evaluate arithmetic equality within rounding/decimal-precision tolerance."""
    if op_kind == "diff":
        return abs((val_a - val_b) - res_signed) <= ROUNDING_TOLERANCE
    if op_kind == "abs_diff":
        return abs(abs(val_a - val_b) - res_signed) <= ROUNDING_TOLERANCE
    if op_kind == "sum":
        return abs((val_a + val_b) - res_signed) <= ROUNDING_TOLERANCE
    if op_kind == "pct" and val_b > 0:
        pct = ((val_a - val_b) / val_b) * 100.0
        return abs(pct - res_signed) <= _pct_tolerance(res_norm)
    return False


def _verify_computed_clauses(
    answer: str,
    cited_passages: list[str],
    normalized_passage_nums: set[str],
) -> tuple[set[str], set[str], list[CalculatedNumber]]:
    """Validate explicit '(computed: ...)' formulas against cited passage operands, units, and precision."""
    verified_norms: set[str] = set()
    rejected_norms: set[str] = set()
    calculated: list[CalculatedNumber] = []
    passage_scales = extract_scale_map(cited_passages)

    for clause_match in _COMPUTED_CLAUSE_PATTERN.finditer(answer):
        clause = clause_match.group(1).strip()
        if "=" not in clause:
            continue
        lhs, rhs = clause.rsplit("=", 1)
        m_rhs = _RHS_CLAUSE_RE.match(rhs)
        if not m_rhs:
            for n_tok in extract_numbers(rhs):
                rejected_norms.add(normalize_numeric_token(n_tok))
            continue

        rhs_raw = m_rhs.group(1).replace(" ", "")
        is_negative_rhs = rhs_raw.startswith("-")
        res_norm = normalize_numeric_token(rhs_raw)
        if not res_norm:
            continue
        try:
            res_signed = -float(res_norm) if is_negative_rhs else float(res_norm)
        except ValueError:
            rejected_norms.add(res_norm)
            continue

        parsed_lhs = _parse_computed_clause_lhs(lhs)
        if parsed_lhs is None:
            rejected_norms.add(res_norm)
            continue
        op_kind, tok_a, tok_b, tok_denom = parsed_lhs

        norm_a = normalize_numeric_token(tok_a)
        norm_b = normalize_numeric_token(tok_b)
        norm_d = normalize_numeric_token(tok_denom) if tok_denom else ""
        if op_kind == "pct" and norm_d != norm_b:
            rejected_norms.add(res_norm)
            continue

        # Operands must be grounded across cited passages, never years or page numbers, and compatible in scale.
        if (
            norm_a not in normalized_passage_nums
            or norm_b not in normalized_passage_nums
            or is_year_token(tok_a, norm_a)
            or is_year_token(tok_b, norm_b)
            or _is_only_page_number(norm_a, cited_passages)
            or _is_only_page_number(norm_b, cited_passages)
        ):
            rejected_norms.add(res_norm)
            continue

        scales_a = passage_scales.get(norm_a, set())
        scales_b = passage_scales.get(norm_b, set())
        if scales_a and scales_b and not (scales_a & scales_b):
            rejected_norms.add(res_norm)
            continue

        try:
            val_a = float(norm_a)
            val_b = float(norm_b)
        except ValueError:
            rejected_norms.add(res_norm)
            continue

        if _evaluate_computed_clause_op(op_kind, val_a, val_b, res_signed, res_norm):
            verified_norms.add(res_norm)
            calculated.append(
                CalculatedNumber(value=rhs_raw, formula=clause, input_values=[tok_a, tok_b])
            )
        else:
            rejected_norms.add(res_norm)

    return verified_norms, rejected_norms, calculated


_MAX_COMPUTED_FACTS_PER_PROMPT = 6
_STANDALONE_SUMMARY_LABELS = (
    "gross margin",
    "gross profit",
    "operating income",
    "operating loss",
    "income from operations",
    "total income from operations",
    "net income",
    "income before",
    "total net sales",
    "total cost of sales",
    "total revenue",
    "total revenues",
    "consolidated revenues",
    "total costs and expenses",
    "total operating expenses",
)
_SECTION_HEADER_KEYWORDS = (
    "net sales",
    "revenues",
    "revenue",
    "cost of sales",
    "cost of revenue",
    "cost of revenues",
    "operating expenses",
    "costs and expenses",
    "operating income",
    "operating profit",
    "shares used",
    "weighted average",
    "earnings per share",
    "year over year percentage",
)
_EXCLUDED_PCT_ROW_TOKENS = (
    "percentage",
    "percent of",
    "of net revenue",
    "of revenue",
    "of sales",
    "non gaap",
)


_YEAR_HEADER_NUM_RE = re.compile(r"\b(20\d{2})\b")
_FORMATTED_AMOUNT_RE = re.compile(r"\$\s*\d|\d,\d{3}")


def _extract_year_header_columns(line: str) -> list[int | None] | None:
    """Parse column fiscal years when a pipe-separated header row identifies columns by year."""
    if "|" not in line:
        return None
    parts = [p.strip() for p in line.split("|")]
    part_years: list[int | None] = []
    year_count = 0
    for p in parts:
        # Ignore data rows that already contain formatted numeric amounts (e.g. '$307,394' or '513,983'),
        # while allowing column headers like '$ Change'.
        if _FORMATTED_AMOUNT_RE.search(p):
            return None
        m = _YEAR_HEADER_NUM_RE.search(p)
        if m:
            part_years.append(int(m.group(1)))
            year_count += 1
        else:
            part_years.append(None)
    if year_count < 2:
        return None
    # If the leading cell is a row-label header (no year), drop it so columns align with cells = split("|")[1:].
    if part_years[0] is None:
        return part_years[1:]
    return part_years


def _question_metric_families(question: str) -> set[str]:
    """Identify canonical cross-company comparison metric families explicitly named by the question."""
    q = re.sub(r"\s+", " ", question.lower()).strip()
    families: set[str] = set()
    if any(k in q for k in ("research and development", "r&d", "r & d")):
        families.add("rd_expense")
    if any(k in q for k in ("operating income", "income from operations", "operating profit")):
        families.add("operating_income")
    if any(k in q for k in ("aws", "google cloud", "cloud revenue", "cloud revenues")) and "operating" not in q:
        families.add("cloud_revenue")
    if any(k in q for k in ("total revenue", "total revenues", "revenue", "revenues", "net sales", "total sales")) and "cloud_revenue" not in families:
        families.add("total_revenue")
    return families


def _classify_cross_company_metric(
    label_norm: str,
    section_norm: str,
    *,
    question_lower: str = "",
) -> str | None:
    """Map an extracted row label + section to a canonical dev comparison metric family."""
    if any(tok in label_norm for tok in _EXCLUDED_PCT_ROW_TOKENS):
        return None
    if any(tok in section_norm for tok in ("cost", "percentage", "percent", "shares used", "weighted average")):
        return None
    if label_norm in ("research and development", "research and development expenses", "research development"):
        return "rd_expense"
    if (
        label_norm in ("operating income", "operating income loss", "income from operations", "total income from operations", "operating profit")
        or (label_norm == "total" and "operating income" in section_norm)
        or (label_norm == "consolidated" and "operating income" in section_norm and "aws" not in question_lower)
        or ("aws" in label_norm and "operating income" in section_norm and "aws" in question_lower)
    ):
        return "operating_income"
    if (
        label_norm in ("aws", "aws net sales", "google cloud", "google cloud revenues", "net sales aws")
        and "operating" not in section_norm
        and "operating" not in label_norm
        and "margin" not in label_norm
    ):
        return "cloud_revenue"
    if (
        label_norm in (
            "net sales",
            "total net sales",
            "revenue",
            "revenues",
            "total revenue",
            "total revenues",
            "consolidated revenues",
        )
        or (label_norm == "consolidated" and ("net sales" in section_norm or not section_norm))
        or (label_norm == "total" and section_norm in ("revenue", "revenues", "net sales"))
    ):
        return "total_revenue"
    return None


def _pct_tolerance(norm: str) -> float:
    """Half-step rounding tolerance at the stated percentage decimal precision."""
    dec_places = len(norm.split(".")[1]) if "." in norm else 0
    return (10.0 ** (-dec_places)) / 2.0 + 1e-6


def _detect_chunk_table_unit(combined: str) -> str | None:
    """Detect chunk-level table scale unit from header, metadata, or passage body."""
    if re.search(r"\b(?:in|are\s+in)\s+millions\b|\[Table Units:.*million", combined, re.IGNORECASE):
        return "million"
    if re.search(r"\b(?:in|are\s+in)\s+billions\b|\[Table Units:.*billion", combined, re.IGNORECASE):
        return "billion"
    if re.search(r"\b(?:in|are\s+in)\s+thousands\b|\[Table Units:.*thousand", combined, re.IGNORECASE):
        return "thousand"
    return None


def _extract_table_row_entry(
    clean_line: str,
    *,
    tag: str,
    ticker: str,
    chunk_fy: int | None,
    default_unit: str,
    current_section: str,
    label_norm: str,
    year_cols: list[int | None] | None,
    question_lower: str,
) -> tuple[dict[str, Any] | None, str]:
    """Extract the primary scalar metric entry from one pipe-delimited financial table row."""
    is_standalone_row = label_norm.startswith("total ") or any(
        tok in label_norm for tok in _STANDALONE_SUMMARY_LABELS
    )
    if is_standalone_row:
        effective_label = label_norm
        row_section = ""
        next_section = ""
    else:
        has_prefix = (
            any(k in current_section for k in ("cost", "expense", "margin", "income", "tax"))
            and current_section not in label_norm
        )
        effective_label = f"{current_section} {label_norm}".strip() if has_prefix else label_norm
        row_section = current_section
        next_section = current_section

    cells = [c.strip() for c in clean_line.split("|")[1:]]
    ordered_cells = cells
    if year_cols and len(year_cols) == len(cells) and chunk_fy in year_cols:
        ordered_cells = [cells[year_cols.index(chunk_fy)]]

    for cell in ordered_cells:
        for num_tok in extract_numbers(cell):
            if "%" in num_tok:
                continue
            norm = normalize_numeric_token(num_tok)
            if is_year_token(num_tok, norm) or is_per_share_context(num_tok, norm, clean_line):
                continue
            if "$" in num_tok or "," in num_tok or (norm.isdigit() and int(norm) > 100):
                try:
                    val = float(norm)
                except ValueError:
                    continue
                entry = {
                    "tag": tag,
                    "ticker": ticker,
                    "fy": chunk_fy,
                    "section": row_section,
                    "label": effective_label,
                    "family": _classify_cross_company_metric(
                        label_norm, row_section, question_lower=question_lower
                    ),
                    "raw_num": norm if "," in norm else f"{int(val):,}" if val.is_integer() else norm,
                    "val": val,
                    "unit": default_unit,
                    "is_dollar": "$" in num_tok or default_unit in ("million", "billion", "thousand"),
                }
                return entry, next_section
    return None, next_section


def _extract_inline_scaled_entries(
    clean_line: str,
    *,
    tag: str,
    ticker: str,
    chunk_fy: int | None,
    current_section: str,
    label_norm: str,
    question_lower: str,
) -> list[dict[str, Any]]:
    """Extract inline scaled currency/numeric expressions (e.g. '$350.0 billion') from prose."""
    out: list[dict[str, Any]] = []
    for m in _SCALE_WITH_UNIT_RE.finditer(clean_line):
        norm = normalize_numeric_token(m.group(1))
        unit = _SCALE_UNIT_FACTORS.get(m.group(2).lower())
        if not norm or not unit or is_year_token(m.group(1), norm):
            continue
        try:
            val = float(norm)
        except ValueError:
            continue
        out.append(
            {
                "tag": tag,
                "ticker": ticker,
                "fy": chunk_fy,
                "section": current_section,
                "label": label_norm,
                "family": _classify_cross_company_metric(
                    label_norm, current_section, question_lower=question_lower
                ),
                "raw_num": m.group(1),
                "val": val,
                "unit": unit,
                "is_dollar": True,
            }
        )
    return out


def _extract_passage_metric_entries(
    chunks: Sequence[Any],
    *,
    question_lower: str,
) -> list[dict[str, Any]]:
    """Extract comparable scalar metric rows from passage headers and tables."""
    entries: list[dict[str, Any]] = []
    for idx, ch in enumerate(chunks, start=1):
        tag = f"P{idx}"
        ticker = str(chunk_prop(ch, "company_ticker") or chunk_prop(ch, "ticker") or "").strip().upper()
        fy_raw = chunk_prop(ch, "fiscal_year", None)
        chunk_fy = int(fy_raw) if fy_raw is not None else None
        header = str(chunk_prop(ch, "header", "") or "")
        text = str(chunk_prop(ch, "text", "") or "")
        meta_units = str(chunk_metadata(ch).get("units", "") or "")
        default_unit = _detect_chunk_table_unit(
            "\n".join(part for part in (header, meta_units, text) if part)
        )

        current_section = ""
        skip_section = False
        year_cols: list[int | None] | None = None
        for line in text.splitlines():
            clean_line = line.strip()
            if not clean_line:
                continue
            parsed_years = _extract_year_header_columns(clean_line)
            if parsed_years is not None:
                year_cols = parsed_years
                continue
            if "|" not in clean_line:
                sec_norm = re.sub(r"\s+", " ", re.sub(r"[^a-z\s]", " ", clean_line.lower())).strip()
                is_header_line = clean_line.endswith(":") or (
                    len(sec_norm) <= 45
                    and not any(c.isdigit() for c in clean_line)
                    and any(k == sec_norm or sec_norm.startswith(k) for k in _SECTION_HEADER_KEYWORDS)
                )
                if is_header_line:
                    skip_section = any(
                        k in sec_norm
                        for k in (
                            "shares used",
                            "weighted average",
                            "earnings per share",
                            "percentage growth",
                            "percentage change",
                        )
                    )
                    current_section = sec_norm
                    continue
            if skip_section:
                continue
            label_raw = clean_line.split("|", 1)[0].strip() if "|" in clean_line else clean_line[:60].strip()
            label_norm = re.sub(r"\s+", " ", re.sub(r"[^a-z\s]", " ", label_raw.lower())).strip()
            if (
                not label_norm
                or any(skip in label_norm for skip in ("fiscal", "ended", "september", "december", "january", "june"))
            ) and "|" not in clean_line:
                continue

            if "|" in clean_line and default_unit:
                entry, current_section = _extract_table_row_entry(
                    clean_line,
                    tag=tag,
                    ticker=ticker,
                    chunk_fy=chunk_fy,
                    default_unit=default_unit,
                    current_section=current_section,
                    label_norm=label_norm,
                    year_cols=year_cols,
                    question_lower=question_lower,
                )
                if entry is not None:
                    entries.append(entry)
            else:
                entries.extend(
                    _extract_inline_scaled_entries(
                        clean_line,
                        tag=tag,
                        ticker=ticker,
                        chunk_fy=chunk_fy,
                        current_section=current_section,
                        label_norm=label_norm,
                        question_lower=question_lower,
                    )
                )
    return entries


def _select_comparable_fact_pair(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    question_families: set[str] | None,
    seen_pairs: set[tuple[str, str, str, str]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], bool] | None:
    """Validate metric comparability and return ordered (older, newer, hi, lo, is_cross_company)."""
    if a["tag"] == b["tag"] or a["unit"] != b["unit"]:
        return None
    is_cross_company = a["ticker"] != b["ticker"]
    if not is_cross_company:
        sa, sb = a["section"], b["section"]
        section_ok = (not sa or not sb) or (sa in sb or sb in sa)
        same_metric = (
            section_ok and a["label"] == b["label"] and len(a["label"]) >= 3 and a["fy"] != b["fy"]
        )
    else:
        fam_a, fam_b = a.get("family"), b.get("family")
        same_family = bool(fam_a and fam_a == fam_b) and (
            question_families is None or fam_a in question_families
        )
        same_metric = same_family and a["fy"] is not None and a["fy"] == b["fy"]
    if not same_metric:
        return None

    if is_cross_company:
        hi, lo = (a, b) if a["val"] >= b["val"] else (b, a)
        older, newer = hi, lo
    else:
        older, newer = (a, b) if (a["fy"] or 0) <= (b["fy"] or 0) else (b, a)
        hi, lo = (newer, older) if newer["val"] >= older["val"] else (older, newer)
    if hi["val"] == lo["val"] or older["val"] <= 0:
        return None

    if is_cross_company:
        k_pair = sorted([(a["ticker"], a["raw_num"]), (b["ticker"], b["raw_num"])])
        pair_key = (k_pair[0][0], k_pair[0][1], k_pair[1][0], k_pair[1][1])
    else:
        pair_key = (older["ticker"], older["raw_num"], newer["ticker"], newer["raw_num"])
    if pair_key in seen_pairs:
        return None
    seen_pairs.add(pair_key)
    return older, newer, hi, lo, is_cross_company


def _build_computed_fact_pair(
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    question_families: set[str] | None,
    seen_pairs: set[tuple[str, str, str, str]],
) -> ComputedFact | None:
    """Compare two extracted metric entries and build a ComputedFact when strictly comparable."""
    selected = _select_comparable_fact_pair(
        a, b, question_families=question_families, seen_pairs=seen_pairs
    )
    if selected is None:
        return None
    older, newer, hi, lo, is_cross_company = selected

    diff_val = abs(hi["val"] - lo["val"])
    diff_str = f"{int(diff_val):,}" if diff_val.is_integer() else f"{diff_val:,.2f}"
    diff_formula = f"(computed: {hi['raw_num']} - {lo['raw_num']} = {diff_str})"
    unit_word = f"{a['unit']}s" if a["unit"] in ("million", "billion", "thousand") else a["unit"]
    unit_label = f"USD {unit_word}"

    if is_cross_company:
        pct_str = ""
        pct_formula = ""
        summary = (
            f"{hi['ticker']} FY{hi['fy']} ([{hi['tag']}]: ${hi['raw_num']} {hi['unit']}) vs "
            f"{lo['ticker']} FY{lo['fy']} ([{lo['tag']}]: ${lo['raw_num']} {lo['unit']}): "
            f"difference = ${diff_str} {hi['unit']} {diff_formula}"
        )
    else:
        pct_val = ((newer["val"] - older["val"]) / older["val"]) * 100.0
        pct_str = f"{pct_val:+.1f}%"
        pct_shown = abs(pct_val) if newer["val"] >= older["val"] else pct_val
        pct_formula = f"(computed: ({newer['raw_num']} - {older['raw_num']}) / {older['raw_num']} = {pct_shown:.1f}%)"
        summary = (
            f"{older['ticker']} FY{older['fy']} ([{older['tag']}]: ${older['raw_num']} {older['unit']}) vs "
            f"{newer['ticker']} FY{newer['fy']} ([{newer['tag']}]: ${newer['raw_num']} {newer['unit']}): "
            f"difference = ${diff_str} {older['unit']} {diff_formula}, change = {pct_str} {pct_formula}"
        )

    return ComputedFact(
        label=newer["label"],
        ticker=f"{hi['ticker']} vs {lo['ticker']}" if is_cross_company else older["ticker"],
        fiscal_year_a=older["fy"],
        fiscal_year_b=newer["fy"],
        tag_a=older["tag"],
        tag_b=newer["tag"],
        value_a_str=older["raw_num"],
        value_b_str=newer["raw_num"],
        unit=unit_label,
        diff_str=diff_str,
        pct_change_str=pct_str,
        diff_formula=diff_formula,
        pct_formula=pct_formula,
        summary_line=summary,
    )


def compute_facts_for_passages(
    chunks: Sequence[Any],
    *,
    question: str | None = None,
) -> list[ComputedFact]:
    """Deterministically compute differences and percent changes from grounded chunk numbers."""
    if len(chunks) < 1:
        return []

    question_lower = question.lower() if question else ""
    question_families = _question_metric_families(question) if question else None
    entries = _extract_passage_metric_entries(chunks, question_lower=question_lower)

    facts: list[ComputedFact] = []
    seen_pairs: set[tuple[str, str, str, str]] = set()
    for i, a in enumerate(entries):
        for b in entries[i + 1 :]:
            fact = _build_computed_fact_pair(
                a,
                b,
                question_families=question_families,
                seen_pairs=seen_pairs,
            )
            if fact is not None:
                facts.append(fact)
                if len(facts) >= _MAX_COMPUTED_FACTS_PER_PROMPT:
                    return facts
    return facts


def format_computed_facts_block(facts: Sequence[ComputedFact]) -> str:
    """Format deterministic ComputedFact items into a prompt-ready block."""
    if not facts:
        return ""
    return "\n".join(f"- {f.summary_line}" for f in facts)


_STATED_YEAR_RANGE_RE = re.compile(
    r"\b(?:from|between)\s+(?:fiscal\s+(?:year\s+)?|FY\s*)?(20\d{2})\s+(?:to|and)\s+(?:fiscal\s+(?:year\s+)?|FY\s*)?(20\d{2})\b",
    re.IGNORECASE,
)


def _extract_stated_year_range(answer: str) -> tuple[int, int] | None:
    m = _STATED_YEAR_RANGE_RE.search(answer)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)))


def _verify_scale_converted_pass(
    answer: str,
    unverified: list[str],
    formula_rejected_norms: set[str],
    cited_passages: list[str],
) -> tuple[list[str], list[str]]:
    """Verify scale-converted values (e.g. $383.3B vs 383,285M), loading scaled values lazily."""
    newly_grounded: list[str] = []
    still_unverified: list[str] = []
    # Delay full passage scan until an unverified token actually carries a scale word.
    scaled_passage_values: list[float] | None = None
    for num in unverified:
        norm = normalize_numeric_token(num)
        if norm in formula_rejected_norms:
            still_unverified.append(num)
            continue
        m_scale = re.search(
            rf"\$?{re.escape(norm)}\s*(trillion|billion|million|thousand)s?\b",
            answer,
            re.IGNORECASE,
        )
        if m_scale:
            if scaled_passage_values is None:
                scaled_passage_values = extract_scaled_passage_values(cited_passages)
            if scaled_passage_values:
                mult = SCALE_MULTIPLIERS.get(m_scale.group(1).lower(), 1.0)
                try:
                    claimed_val = float(norm) * mult
                    tol = get_number_precision_tolerance(norm, mult)
                    if any(abs(pv - claimed_val) <= tol for pv in scaled_passage_values):
                        newly_grounded.append(num)
                        continue
                except ValueError:
                    pass
        still_unverified.append(num)
    return newly_grounded, still_unverified


def _derive_from_same_passage(
    num: str,
    norm: str,
    val: float,
    cited_passages: list[str],
    grounded: list[str],
) -> CalculatedNumber | None:
    """Verify a derived diff, pct diff, or sum strictly within one cited passage."""
    for passage in cited_passages:
        norm_chunk_nums = {normalize_numeric_token(cn) for cn in extract_numbers(passage)}
        chunk_inputs = [
            g for g in grounded if g in passage or (normalize_numeric_token(g) in norm_chunk_nums)
        ]
        if len(chunk_inputs) < 2:
            continue

        for i, a_str in enumerate(chunk_inputs):
            try:
                val_a = float(normalize_numeric_token(a_str))
            except ValueError:
                continue
            for j, b_str in enumerate(chunk_inputs):
                if i == j:
                    continue
                try:
                    val_b = float(normalize_numeric_token(b_str))
                except ValueError:
                    continue

                if abs(abs(val_a - val_b) - val) <= ROUNDING_TOLERANCE:
                    return CalculatedNumber(
                        value=num,
                        formula=f"|{a_str} - {b_str}| = {num}",
                        input_values=[a_str, b_str],
                    )
                if "%" in num and val_b > 0:
                    pct = (abs(val_a - val_b) / val_b) * 100.0
                    if abs(pct - val) <= _pct_tolerance(norm):
                        return CalculatedNumber(
                            value=num,
                            formula=f"|{a_str} - {b_str}| / {b_str} = {num}",
                            input_values=[a_str, b_str],
                        )
                if abs((val_a + val_b) - val) <= ROUNDING_TOLERANCE:
                    return CalculatedNumber(
                        value=num,
                        formula=f"{a_str} + {b_str} = {num}",
                        input_values=[a_str, b_str],
                    )
    return None


def _match_computed_fact(
    num: str,
    norm: str,
    val: float,
    chunk_facts: list[ComputedFact],
    stated_range: tuple[int, int] | None,
    answer_norm_set: set[str],
    normalized_passage_nums: set[str],
) -> ComputedFact | None:
    """Match an unverified number against a ComputedFact whose operands appear in answer & chunks."""
    for fact in chunk_facts:
        if stated_range is not None and {fact.fiscal_year_a, fact.fiscal_year_b} != {
            stated_range[0],
            stated_range[1],
        }:
            continue
        norm_a_str = normalize_numeric_token(fact.value_a_str)
        norm_b_str = normalize_numeric_token(fact.value_b_str)
        if not (
            norm_a_str in answer_norm_set
            and norm_b_str in answer_norm_set
            and norm_a_str in normalized_passage_nums
            and norm_b_str in normalized_passage_nums
        ):
            continue
        diff_norm = normalize_numeric_token(fact.diff_str)
        try:
            val_a = float(norm_a_str)
            val_b = float(norm_b_str)
        except ValueError:
            continue
        if "%" not in num and diff_norm:
            try:
                if abs(float(diff_norm) - val) <= ROUNDING_TOLERANCE:
                    return fact
            except ValueError:
                pass
        if "%" in num and val_a > 0:
            exact_pct = ((val_b - val_a) / val_a) * 100.0
            tol = _pct_tolerance(norm)
            if abs(abs(exact_pct) - val) <= tol or abs(exact_pct - val) <= tol:
                return fact
    return None


def _partition_direct_grounded(
    answer_nums: list[str],
    combined_passages: str,
    normalized_passage_nums: set[str],
    formula_verified_norms: set[str],
    formula_rejected_norms: set[str],
) -> tuple[list[str], list[str]]:
    """Split extracted answer numbers into directly grounded tokens vs candidates for fallback passes."""
    grounded: list[str] = []
    unverified: list[str] = []
    for num in answer_nums:
        norm = normalize_numeric_token(num)
        if norm in formula_rejected_norms and norm not in normalized_passage_nums:
            unverified.append(num)
        elif (
            num in combined_passages
            or (norm and norm in normalized_passage_nums)
            or (norm and norm in formula_verified_norms)
        ):
            grounded.append(num)
        else:
            unverified.append(num)
    return grounded, unverified


def _derive_same_passage_pass(
    unverified: list[str],
    cited_passages: list[str],
    grounded: list[str],
    formula_rejected_norms: set[str],
) -> tuple[list[CalculatedNumber], list[str]]:
    """Attempt intra-passage arithmetic derivation for remaining unverified numbers."""
    calculated: list[CalculatedNumber] = []
    still_unverified: list[str] = []
    for num in unverified:
        norm = normalize_numeric_token(num)
        if norm in formula_rejected_norms:
            still_unverified.append(num)
            continue
        try:
            val = float(norm)
        except ValueError:
            still_unverified.append(num)
            continue
        calc = _derive_from_same_passage(num, norm, val, cited_passages, grounded)
        if calc is not None:
            calculated.append(calc)
        else:
            still_unverified.append(num)
    return calculated, still_unverified


def _match_computed_facts_pass(
    answer: str,
    answer_nums: list[str],
    still_unverified: list[str],
    cited_chunks: Sequence[Any],
    normalized_passage_nums: set[str],
    formula_rejected_norms: set[str],
) -> tuple[list[CalculatedNumber], list[str]]:
    """Match remaining unverified numbers against cross-chunk ComputedFact provenance."""
    chunk_facts = compute_facts_for_passages(cited_chunks)
    if not chunk_facts:
        return [], still_unverified

    stated_range = _extract_stated_year_range(answer)
    answer_norm_set = {normalize_numeric_token(tok) for tok in answer_nums}
    calculated: list[CalculatedNumber] = []
    final_unverified: list[str] = []
    for num in still_unverified:
        norm = normalize_numeric_token(num)
        if norm in formula_rejected_norms or not norm:
            final_unverified.append(num)
            continue
        try:
            val = float(norm)
        except ValueError:
            final_unverified.append(num)
            continue
        matched_fact = _match_computed_fact(
            num, norm, val, chunk_facts, stated_range, answer_norm_set, normalized_passage_nums
        )
        if matched_fact is not None:
            calculated.append(
                CalculatedNumber(
                    value=num,
                    formula=matched_fact.pct_formula if "%" in num else matched_fact.diff_formula,
                    input_values=[matched_fact.value_b_str, matched_fact.value_a_str],
                )
            )
        else:
            final_unverified.append(num)
    return calculated, final_unverified


def verify_numbers_grounded(
    answer: str,
    cited_passages: list[str],
    *,
    cited_chunks: Sequence[Any] | None = None,
) -> NumberCheckResult:
    """Verify that every number appearing in the answer exists in at least one cited passage,
    or can be mathematically derived from grounded input numbers within the same cited passage
    or via same-metric/same-unit ComputedFact provenance across cited chunks.
    """
    answer_nums = extract_numbers(answer)
    if not answer_nums:
        return NumberCheckResult(is_verified=True)

    combined_passages = " ".join(cited_passages)
    normalized_passage_nums = {
        normalize_numeric_token(n) for n in extract_numbers(combined_passages)
    }
    formula_verified_norms, formula_rejected_norms, calculated = _verify_computed_clauses(
        answer, cited_passages, normalized_passage_nums
    )
    grounded, unverified = _partition_direct_grounded(
        answer_nums,
        combined_passages,
        normalized_passage_nums,
        formula_verified_norms,
        formula_rejected_norms,
    )
    scale_grounded, unverified = _verify_scale_converted_pass(
        answer, unverified, formula_rejected_norms, cited_passages
    )
    grounded.extend(scale_grounded)

    same_passage_calcs, still_unverified = _derive_same_passage_pass(
        unverified, cited_passages, grounded, formula_rejected_norms
    )
    calculated.extend(same_passage_calcs)

    if still_unverified and cited_chunks:
        fact_calcs, still_unverified = _match_computed_facts_pass(
            answer,
            answer_nums,
            still_unverified,
            cited_chunks,
            normalized_passage_nums,
            formula_rejected_norms,
        )
        calculated.extend(fact_calcs)

    return NumberCheckResult(
        is_verified=len(still_unverified) == 0,
        answer_numbers=answer_nums,
        grounded_numbers=grounded,
        calculated_numbers=calculated,
        unverified_numbers=still_unverified,
    )


@dataclass(frozen=True)
class TableUnitCheckResult:
    """Outcome of checking that financial table numbers carry an explicit unit and scale."""

    is_valid: bool
    table_numbers_found: list[str]
    unscaled_table_numbers: list[str]


def is_per_share_context(num: str, norm: str, text: str) -> bool:
    """Check whether a number is used in a per-share, per-RSU, or EPS context in the text."""
    escaped_num = re.escape(num)
    escaped_norm = re.escape(norm)
    patterns = [
        # Number followed by per share / per RSU / /share
        rf"{escaped_num}\s*(?:per\s+(?:share|RSU|common\s+share)|/\s*share)",
        rf"{escaped_norm}\s*(?:per\s+(?:share|RSU|common\s+share)|/\s*share)",
        # Proximity to EPS or per-share descriptions within ~60 chars
        rf"(?:EPS|earnings\s+per\s+share|per-share|per\s+share|fair\s+value\s+per\s+RSU|dividends\s+per\s+share)[^.;\n]{{0,60}}\$?{escaped_num}",
        rf"(?:EPS|earnings\s+per\s+share|per-share|per\s+share|fair\s+value\s+per\s+RSU|dividends\s+per\s+share)[^.;\n]{{0,60}}\$?{escaped_norm}",
        rf"\$?{escaped_num}[^.;\n]{{0,60}}(?:per\s+share|/share|per-share|per\s+RSU)",
        rf"\$?{escaped_norm}[^.;\n]{{0,60}}(?:per\s+share|/share|per-share|per\s+RSU)",
    ]
    for pat in patterns:
        if re.search(pat, text, re.IGNORECASE):
            return True
    return False


def verify_table_number_units(
    answer: str,
    table_passages: list[str],
) -> TableUnitCheckResult:
    """Verify that numbers originating from financial tables carry their unit and scale.

    Financial statement tables in SEC filings state figures in millions or thousands.
    For example, a table figure of $209,586 must appear as '$209,586 million' (or with billion/thousand).
    A bare '$209,586' without a scale word in the answer is flagged as unscaled.
    Percentages (e.g. 4%), fiscal years (e.g. 2024, 2025), and per-share values (e.g. $6.11 per share)
    are excluded from the scale requirement.
    """
    if not table_passages:
        return TableUnitCheckResult(is_valid=True, table_numbers_found=[], unscaled_table_numbers=[])

    table_nums: set[str] = set()
    for tp in table_passages:
        for n in extract_numbers(tp):
            if "%" in n:
                continue
            norm = normalize_numeric_token(n)
            # Skip standard calendar/fiscal years
            if is_year_digits(norm):
                continue
            # If the number in the table passage is inherently a per-share or per-RSU value, do not require scale
            if is_per_share_context(n, norm, tp):
                continue
            if "$" in n or "," in n or (norm.isdigit() and int(norm) > 100):
                table_nums.add(n)
                table_nums.add(norm)

    answer_nums = extract_numbers(answer)
    table_nums_in_answer: list[str] = []
    unscaled: list[str] = []

    for num in answer_nums:
        if "%" in num or re.search(r"\b" + re.escape(num) + r"%", answer):
            continue
        norm = normalize_numeric_token(num)
        if is_year_digits(norm):
            continue

        # Check if used in a per-share or EPS context in the answer
        if is_per_share_context(num, norm, answer):
            continue

        if num in table_nums or norm in table_nums:
            table_nums_in_answer.append(num)
            # Check whether this number is followed by a scale unit word
            num_pattern = re.compile(
                re.escape(num)
                + r"(?:\s+(?:in|of|or))?\s*(?:million|millions|billion|billions|thousand|thousands)\b",
                re.IGNORECASE,
            )
            norm_pattern = re.compile(
                r"\$?"
                + re.escape(norm)
                + r"(?:\s+(?:in|of|or))?\s*(?:million|millions|billion|billions|thousand|thousands)\b",
                re.IGNORECASE,
            )
            if not (num_pattern.search(answer) or norm_pattern.search(answer)):
                unscaled.append(num)

    return TableUnitCheckResult(
        is_valid=len(unscaled) == 0,
        table_numbers_found=table_nums_in_answer,
        unscaled_table_numbers=unscaled,
    )


@dataclass(frozen=True)
class GoldenFactCheckResult:
    """Outcome of verifying that an answer satisfies reference facts from golden_v0.yaml."""

    is_valid: bool
    missing_facts: list[str]


def verify_golden_g01_facts(answer: str) -> GoldenFactCheckResult:
    """Verify that an answer to question G01 satisfies expected facts from golden_v0.yaml:

    - iPhone net sales in FY2025: $209,586 million
    - iPhone net sales in FY2024: $201,183 million
    - Change: 4% (or $8.4 billion)
    - Both fiscal years (2024 and 2025) explicitly named
    """
    missing: list[str] = []

    # 1. FY2025 iPhone sales: 209,586 with million
    has_2025_sales = bool(
        re.search(r"209,586\s*(?:million|in\s+millions)", answer, re.IGNORECASE)
        and re.search(r"(?:2025|FY2025)", answer)
    )
    if not has_2025_sales:
        missing.append("iPhone net sales of $209,586 million in fiscal 2025")

    # 2. FY2024 iPhone sales: 201,183 with million
    has_2024_sales = bool(
        re.search(r"201,183\s*(?:million|in\s+millions)", answer, re.IGNORECASE)
        and re.search(r"(?:2024|FY2024)", answer)
    )
    if not has_2024_sales:
        missing.append("iPhone net sales of $201,183 million in fiscal 2024")

    # 3. Change: 4% or $8.4 billion
    has_change = bool(re.search(r"4\s*%", answer) or re.search(r"8\.4\s*billion", answer, re.IGNORECASE))
    if not has_change:
        missing.append("Change of 4% (or $8.4 billion)")

    # 4. Both fiscal years explicitly named
    if not ("2025" in answer and "2024" in answer):
        missing.append("Both fiscal years (2024 and 2025) explicitly named")

    return GoldenFactCheckResult(
        is_valid=len(missing) == 0,
        missing_facts=missing,
    )
