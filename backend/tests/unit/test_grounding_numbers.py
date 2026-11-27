"""Unit tests for numeric grounding verification (Condition 5)."""

from types import SimpleNamespace

from app.grounding.numbers import (
    compute_facts_for_passages,
    extract_numbers,
    format_computed_facts_block,
    verify_numbers_grounded,
    verify_table_number_units,
)


def test_extract_numbers_various_formats() -> None:
    """Extract currency, percentages, integers, and floats correctly."""
    text = "Net sales rose 4% to $209,586 million from $201,183 in 2024. Leases: $11,205.50."
    nums = extract_numbers(text)
    assert "4%" in nums
    assert "$209,586" in nums or "209,586" in nums
    assert "$201,183" in nums or "201,183" in nums
    assert "2024" in nums
    assert "$11,205.50" in nums or "11,205.50" in nums


def test_exact_numbers_matching_pass() -> None:
    """All numbers appearing in answer exist in cited passages."""
    answer = "Apple's iPhone net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in fiscal 2024."
    passage = "Net sales by product: iPhone | $209,586 | 4% | $201,183 | Fiscal Year 2025 ended September 27, 2025. Fiscal 2024."

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is True
    assert len(result.unverified_numbers) == 0


def test_unverified_hallucinated_number_flagged() -> None:
    """An invented number not present in any passage must be flagged as unverified."""
    answer = "iPhone sales were $250,000 million in 2025, up 15% from $201,183."
    passage = "Net sales: iPhone $209,586 in 2025, $201,183 in 2024."

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is False
    assert "$250,000" in result.unverified_numbers or "250,000" in result.unverified_numbers
    assert "15%" in result.unverified_numbers


def test_empty_numbers_pass() -> None:
    """An answer with no numbers passes verification vacuously."""
    answer = "The filing did not disclose specific operational details for this segment."
    passage = "Some unrelated text."
    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is True
    assert len(result.answer_numbers) == 0


def test_table_numbers_with_units_pass() -> None:
    """Numbers originating from tables carrying unit and scale ('$209,586 million') pass."""
    answer = "iPhone net sales were $209,586 million in fiscal 2025, up 4% from $201,183 million in fiscal 2024."
    table_passage = "Net sales by product: iPhone | $209,586 | 4% | $201,183"

    result = verify_table_number_units(answer, [table_passage])
    assert result.is_valid is True
    assert len(result.unscaled_table_numbers) == 0


def test_table_number_without_unit_flagged() -> None:
    """A financial table number without its scale unit ('$209,586' instead of '$209,586 million') is flagged."""
    answer = "iPhone net sales in fiscal 2025 were $209,586, up 4% from $201,183."
    table_passage = "Net sales by product: iPhone | $209,586 | 4% | $201,183"

    result = verify_table_number_units(answer, [table_passage])
    assert result.is_valid is False
    assert "$209,586" in result.unscaled_table_numbers
    assert "$201,183" in result.unscaled_table_numbers


def test_verify_table_units_per_share_eps_not_flagged() -> None:
    """EPS amounts and per-share figures (e.g. $6.11 per share) must not be flagged as unscaled."""
    answer = (
        "Apple reported basic earnings per share of $6.11 per share and diluted EPS of $6.08 per share in 2025, "
        "while total net income was $93,736 million."
    )
    table_passage = (
        "Earnings Per Share (in millions, except per-share amounts):\n"
        "Basic earnings per share | $6.11 | $6.13\n"
        "Diluted earnings per share | $6.08 | $6.08\n"
        "Net income | $93,736 | $96,995"
    )

    result = verify_table_number_units(answer, [table_passage])
    assert result.is_valid is True
    assert "$6.11" not in result.unscaled_table_numbers
    assert "$6.08" not in result.unscaled_table_numbers
    assert "$93,736" not in result.unscaled_table_numbers


def test_verify_table_units_percentage_and_years_not_flagged() -> None:
    """Percentages (4%, 12%) and fiscal years (2024, 2025) must never be flagged as unscaled table figures."""
    answer = "Gross margin was 46.2% in 2025 compared to 44.1% in 2024."
    table_passage = "Gross margin percentage | 46.2% | 44.1% | 2025 | 2024"

    result = verify_table_number_units(answer, [table_passage])
    assert result.is_valid is True
    assert len(result.unscaled_table_numbers) == 0


def test_verify_table_units_rsu_table_thousands_passed() -> None:
    """RSU table with units in thousands passes when properly scaled ('163,326 thousand RSUs')."""
    answer = (
        "As of September 28, 2024, the balance was 163,326 thousand RSUs with a weighted-average "
        "grant-date fair value of $158.73 per RSU."
    )
    table_passage = (
        "RSU Activity (in thousands, except per RSU amounts):\n"
        "Number of RSUs (in thousands) | Weighted-Average Grant-Date Fair Value Per RSU\n"
        "Balance as of September 28, 2024 | 163,326 | $158.73"
    )

    result = verify_table_number_units(answer, [table_passage])
    assert result.is_valid is True
    assert len(result.unscaled_table_numbers) == 0


def test_verify_table_units_rsu_table_thousands_unscaled_flagged() -> None:
    """RSU table number in thousands is flagged if stated bare without scale ('163,326 RSUs')."""
    answer = "The balance was 163,326 RSUs with grant-date fair value of $158.73 per RSU."
    table_passage = (
        "RSU Activity (in thousands, except per RSU amounts):\n"
        "Number of RSUs (in thousands) | Weighted-Average Grant-Date Fair Value Per RSU\n"
        "Balance as of September 28, 2024 | 163,326 | $158.73"
    )

    result = verify_table_number_units(answer, [table_passage])
    assert result.is_valid is False
    assert "163,326" in result.unscaled_table_numbers
    # But per-RSU value $158.73 is not flagged
    assert "$158.73" not in result.unscaled_table_numbers


def test_calculated_derived_number_labeled_calculated() -> None:
    """A derived number computed from passage numbers ($209,586 - $201,183 = $8,403) is labeled calculated."""
    answer = "iPhone net sales rose by $8,403 million from $201,183 million in fiscal 2024 to $209,586 million in 2025."
    passage = "iPhone | $209,586 | $201,183 | fiscal 2025 | 2024"

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is True
    assert len(result.unverified_numbers) == 0
    assert len(result.calculated_numbers) == 1
    calc = result.calculated_numbers[0]
    assert "$8,403" in calc.value or "8,403" in calc.value
    assert "$209,586" in calc.input_values or "209,586" in calc.input_values
    assert "$201,183" in calc.input_values or "201,183" in calc.input_values


def test_unverified_unsupported_computed_number_fails() -> None:
    """A purported computed number that does not match input arithmetic must be flagged as unverified."""
    answer = "iPhone net sales rose by $9,999 million from $201,183 million to $209,586 million."
    passage = "iPhone | $209,586 | $201,183 | fiscal 2025 | 2024"

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is False
    assert any("9,999" in u for u in result.unverified_numbers)


def test_coincidental_difference_across_different_chunks_rejected() -> None:
    """Inputs to a calculated number must come from the same chunk; cross-chunk coincidences fail."""
    passage_1 = "Total product revenue reached $500,000 million in fiscal 2025."
    passage_2 = "Selling, general and administrative expense was $490,000 million in fiscal 2025."
    # 500,000 - 490,000 = 10,000, but inputs are on separate passages
    answer = "Operating margin was $10,000 million in fiscal 2025."

    result = verify_numbers_grounded(answer, [passage_1, passage_2])
    assert result.is_verified is False
    assert any("10,000" in u for u in result.unverified_numbers)
    assert len(result.calculated_numbers) == 0


def test_parenthesized_negative_number_grounding_passes() -> None:
    """Grounding verifier handles parenthesized negative table numbers (76,845)."""
    passage = "RSUs vested: (76,845) in fiscal 2025."
    answer = "During fiscal 2025, vested RSUs totaled (76,845)."

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is True
    assert len(result.unverified_numbers) == 0


def test_scale_conversion_precision_tolerance_383_3_billion_passes() -> None:
    """$383.3 billion matches 383,285 million within +/-0.05 billion precision tolerance."""
    passage = "Total net sales were $383,285 million in fiscal 2023."
    answer = "Apple reported net sales of $383.3 billion in fiscal 2023."

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is True
    assert len(result.unverified_numbers) == 0
    assert "$383.3" in result.grounded_numbers or "383.3" in result.grounded_numbers


def test_scale_conversion_precision_tolerance_383_0_billion_fails() -> None:
    """$383.0 billion fails against 383,285 million because 383,285 is outside +/-0.05 billion."""
    passage = "Total net sales were $383,285 million in fiscal 2023."
    answer = "Apple reported net sales of $383.0 billion in fiscal 2023."

    result = verify_numbers_grounded(answer, [passage])
    assert result.is_verified is False
    assert any("383.0" in u for u in result.unverified_numbers)


def test_deterministic_computed_facts_and_validator_g16_g19_pass_g18_rejected() -> None:
    """Computed facts handle cross-filing G16/G19 and reject G18's bogus $287,959 / 350,000 subtraction."""
    p_aapl_21 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="AAPL | 10-K | FY2021",
        text="(In millions)\niPhone | $191,973\nServices | $68,425",
    )
    p_aapl_25 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="AAPL | 10-K | FY2025",
        text="(In millions)\niPhone | $209,586\nServices | $109,158",
    )
    facts = compute_facts_for_passages([p_aapl_21, p_aapl_25])
    block = format_computed_facts_block(facts)
    assert "(computed: 209,586 - 191,973 = 17,613)" in block
    assert "(computed: (209,586 - 191,973) / 191,973 = 9.2%)" in block
    assert "(computed: 109,158 - 68,425 = 40,733)" in block

    # G16 / G19 style answers citing separate passages with (computed: ...) pass
    p21_full = f"{p_aapl_21.header}\n{p_aapl_21.text}"
    p25_full = f"{p_aapl_25.header}\n{p_aapl_25.text}"
    g16_ans = (
        "Apple's iPhone net sales increased from $191,973 million in fiscal 2021 to $209,586 million "
        "in fiscal 2025, an increase of $17,613 million (computed: 209,586 - 191,973 = 17,613) "
        "or 9.2% (computed: (209,586 - 191,973) / 191,973 = 9.2%)."
    )
    res_g16 = verify_numbers_grounded(g16_ans, [p21_full, p25_full])
    assert res_g16.is_verified is True
    assert len(res_g16.calculated_numbers) == 2

    g19_ans = (
        "Apple's Services net sales increased from $68,425 million in fiscal 2021 to $109,158 million "
        "in fiscal 2025, a growth of $40,733 million (computed: 109,158 - 68,425 = 40,733)."
    )
    assert verify_numbers_grounded(g19_ans, [p21_full, p25_full]).is_verified is True

    # Coarse billion figure ($350.0 billion) must NOT generate a fake million-level difference
    p_amzn = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2024,
        header="AMZN | 10-K | FY2024",
        text="(In millions)\nNet sales | $637,959",
    )
    p_googl_coarse = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2024,
        header="GOOGL | 10-K | FY2024",
        text="Consolidated revenues were $350.0 billion in fiscal 2024.",
    )
    assert compute_facts_for_passages([p_amzn, p_googl_coarse]) == []

    # G18's wrong $287,959 (using hallucinated 350,000 or mismatched scales) is rejected
    bad_g18_1 = (
        "Amazon's net sales exceeded Alphabet's by $287,959 million "
        "(computed: 637,959 - 350,000 = 287,959)."
    )
    res_bad_1 = verify_numbers_grounded(bad_g18_1, [p_amzn.text, p_googl_coarse.text])
    assert res_bad_1.is_verified is False
    assert any("287,959" in u for u in res_bad_1.unverified_numbers)

    bad_g18_2 = (
        "Amazon's net sales exceeded Alphabet's by $287,959 million "
        "(computed: 637,959 - 350.0 = 287,959)."
    )
    res_bad_2 = verify_numbers_grounded(bad_g18_2, [p_amzn.text, p_googl_coarse.text])
    assert res_bad_2.is_verified is False
    assert any("287,959" in u for u in res_bad_2.unverified_numbers)

    # Reject years/page numbers used as operands in (computed: ...)
    bad_year_calc = "Apple grew $4 million (computed: 2025 - 2021 = 4)."
    assert verify_numbers_grounded(bad_year_calc, ["fiscal 2025 vs fiscal 2021"]).is_verified is False


def test_cross_chunk_computed_fact_provenance_g19_and_g67_pct() -> None:
    """Same-metric ComputedFact provenance validates G19 implicit diff and G67 rounded % across chunks."""
    p_aapl_21 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="AAPL | 10-K | FY2021",
        text="(In millions)\nServices | $68,425",
    )
    p_aapl_25 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="AAPL | 10-K | FY2025",
        text="(In millions)\nServices | $109,158",
    )
    g19_no_formula = (
        "Apple's Services net sales increased by $40,733 million from fiscal 2021 to fiscal 2025, "
        "rising from $68,425 million in fiscal 2021 to $109,158 million in fiscal 2025."
    )
    res_g19 = verify_numbers_grounded(
        g19_no_formula,
        [f"{p_aapl_21.header}\n{p_aapl_21.text}", f"{p_aapl_25.header}\n{p_aapl_25.text}"],
        cited_chunks=[p_aapl_21, p_aapl_25],
    )
    assert res_g19.is_verified is True

    # G67 cross-chunk rounded percentage (~107% for 128,725 vs 62,202 = 106.95%) passes when operands appear in sentence;
    # wrong 108% or standalone percentage without operands/formula fails.
    p_aws_21 = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2021,
        header="AMZN | 10-K | FY2021",
        text="(In millions)\nAWS | $62,202",
    )
    p_aws_25 = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2025,
        header="AMZN | 10-K | FY2025",
        text="(In millions)\nAWS | $128,725",
    )
    aws_passages = [f"{p_aws_21.header}\n{p_aws_21.text}", f"{p_aws_25.header}\n{p_aws_25.text}"]
    assert (
        verify_numbers_grounded(
            "AWS grew from $62,202 million to $128,725 million, about 107% growth over the period.",
            aws_passages,
            cited_chunks=[p_aws_21, p_aws_25],
        ).is_verified
        is True
    )
    assert (
        verify_numbers_grounded(
            "AWS grew from $62,202 million to $128,725 million, about 108% growth over the period.",
            aws_passages,
            cited_chunks=[p_aws_21, p_aws_25],
        ).is_verified
        is False
    )
    assert (
        verify_numbers_grounded(
            "That equals about 107% growth over the period.",
            aws_passages,
            cited_chunks=[p_aws_21, p_aws_25],
        ).is_verified
        is False
    )

    # Bogus G18 subtraction remains rejected even when cited_chunks are supplied.
    p_amzn = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2024,
        header="AMZN | 10-K | FY2024",
        text="(In millions)\nNet sales | $637,959",
    )
    p_googl_coarse = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2024,
        header="GOOGL | 10-K | FY2024",
        text="Consolidated revenues were $350.0 billion in fiscal 2024.",
    )
    bad_g18_1 = (
        "Amazon's net sales exceeded Alphabet's by $287,959 million "
        "(computed: 637,959 - 350,000 = 287,959)."
    )
    assert (
        verify_numbers_grounded(
            bad_g18_1,
            [p_amzn.text, p_googl_coarse.text],
            cited_chunks=[p_amzn, p_googl_coarse],
        ).is_verified
        is False
    )


def test_adversarial_2a_stated_year_range_mismatch_rejected() -> None:
    """Adversarial 2a: 'from FY2021 to FY2025' with a difference matching FY2023->FY2025 is rejected."""
    p_21 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="AAPL | 10-K | FY2021",
        text="(In millions)\nServices | $68,425",
    )
    p_23 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2023,
        header="AAPL | 10-K | FY2023",
        text="(In millions)\nServices | $85,200",
    )
    p_25 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="AAPL | 10-K | FY2025",
        text="(In millions)\nServices | $109,158",
    )
    passages = [f"{p.header}\n{p.text}" for p in (p_21, p_23, p_25)]
    # 109,158 - 85,200 = 23,958 (FY2023->FY2025 diff) falsely attributed to FY2021->FY2025
    bad_range_diff = (
        "Apple's Services revenue grew by $23,958 million from FY2021 to FY2025, "
        "rising from $68,425 million in FY2021 to $109,158 million in FY2025."
    )
    res_bad = verify_numbers_grounded(bad_range_diff, passages, cited_chunks=[p_21, p_23, p_25])
    assert res_bad.is_verified is False
    assert any("23,958" in u or "23958" in u for u in res_bad.unverified_numbers)

    # True FY2021->FY2025 diff (40,733) passes for stated FY2021->FY2025
    good_range_diff = (
        "Apple's Services revenue grew by $40,733 million from FY2021 to FY2025, "
        "rising from $68,425 million in FY2021 to $109,158 million in FY2025."
    )
    assert verify_numbers_grounded(good_range_diff, passages, cited_chunks=[p_21, p_23, p_25]).is_verified is True


def test_adversarial_2b_mismatched_units_pair_rejected() -> None:
    """Adversarial 2b: Same-label pair with mismatched units (millions vs billions) is rejected."""
    p_millions = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2024,
        header="AAPL | 10-K | FY2024",
        text="(In millions)\nServices | $96,169",
    )
    p_billions = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="AAPL | 10-K | FY2025",
        text="(In billions)\nServices | $109.2",
    )
    # Naive subtraction across mixed scales (96,169 - 109.2 = 96,059.8) must NOT verify
    bad_mixed = "Apple's Services revenue changed by $96,059.8 million from FY2024 to FY2025."
    res = verify_numbers_grounded(
        bad_mixed,
        [f"{p_millions.header}\n{p_millions.text}", f"{p_billions.header}\n{p_billions.text}"],
        cited_chunks=[p_millions, p_billions],
    )
    assert res.is_verified is False


def test_adversarial_2c_about_percent_tolerance_limited_to_stated_precision() -> None:
    """Adversarial 2c: 'about N%' tolerance is strictly limited to rounding at stated decimal precision."""
    p_21 = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2021,
        header="AMZN | 10-K | FY2021",
        text="(In millions)\nAWS | $62,202",
    )
    p_25 = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2025,
        header="AMZN | 10-K | FY2025",
        text="(In millions)\nAWS | $128,725",
    )
    passages = [f"{p_21.header}\n{p_21.text}", f"{p_25.header}\n{p_25.text}"]
    # Exact change: (128,725 - 62,202) / 62,202 = 106.9467%
    assert verify_numbers_grounded(
        "AWS net sales grew from $62,202 million to $128,725 million, about 107% growth.",
        passages,
        cited_chunks=[p_21, p_25],
    ).is_verified is True
    assert verify_numbers_grounded(
        "AWS net sales grew from $62,202 million to $128,725 million, about 106% growth.",
        passages,
        cited_chunks=[p_21, p_25],
    ).is_verified is False
    assert verify_numbers_grounded(
        "AWS net sales grew from $62,202 million to $128,725 million, about 106.9% growth.",
        passages,
        cited_chunks=[p_21, p_25],
    ).is_verified is True
    assert verify_numbers_grounded(
        "AWS net sales grew from $62,202 million to $128,725 million, about 107.1% growth.",
        passages,
        cited_chunks=[p_21, p_25],
    ).is_verified is False


def test_adversarial_2f_g18_and_coincidental_diff_still_fail() -> None:
    """Adversarial 2f: Verbatim G18 wrong $287,959 and coincidental diff across chunks stay rejected."""
    p_amzn = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2024,
        header="AMZN | 10-K | FY2024",
        text="(In millions)\nTotal net sales | $637,959",
    )
    p_googl = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2024,
        header="GOOGL | 10-K | FY2024",
        text="(In millions)\nRevenues | $350,018",
    )
    g18_verbatim = (
        "Amazon’s fiscal 2024 net sales ($637,959 million) exceeded Alphabet’s by $287,959 million "
        "after converting Alphabet’s reported $350.0 billion to $350,000 million."
    )
    assert (
        verify_numbers_grounded(
            g18_verbatim,
            [p_amzn.text, p_googl.text],
            cited_chunks=[p_amzn, p_googl],
        ).is_verified
        is False
    )
    test_coincidental_difference_across_different_chunks_rejected()


def test_computed_facts_reads_metadata_units_and_guards_pnl_subsections() -> None:
    """Real SEC table chunks store units in metadata_['units'] and repeat Services under Net/Cost of sales."""
    p21_income = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="Apple Inc. | 10-K | FY2021 (ended Sep 25, 2021) | Item 8",
        metadata_={"units": "(In millions, except number of shares, which are reflected in thousands, and per-share amounts)"},
        text=(
            "Net sales:\n"
            "Products | $297,392 | $220,747\n"
            "Services | 68,425 | 53,768\n"
            "Cost of sales:\n"
            "Products | 192,266 | 151,286\n"
            "Services | 20,715 | 18,273\n"
            "Shares used in computing earnings per share:\n"
            "Basic | 16,701,272 | 17,352,119"
        ),
    )
    p25_income = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="Apple Inc. | 10-K | FY2025 (ended Sep 27, 2025) | Item 8",
        metadata_={"units": "(In millions, except number of shares, which are reflected in thousands, and per-share amounts)"},
        text=(
            "Net sales:\n"
            "Products | $307,003 | $294,866\n"
            "Services | 109,158 | 96,169\n"
            "Cost of sales:\n"
            "Products | 194,116 | 185,233\n"
            "Services | 26,844 | 25,119\n"
            "Shares used in computing earnings per share:\n"
            "Basic | 14,948,500 | 15,343,783"
        ),
    )
    facts = compute_facts_for_passages([p21_income, p25_income])
    diffs = {(f.value_a_str, f.value_b_str, f.diff_str) for f in facts}
    assert ("68,425", "109,158", "40,733") in diffs
    assert ("20,715", "26,844", "6,129") in diffs
    # Net sales Services (68,425) must NEVER cross-pair with Cost of sales Services (26,844), nor shares as $M
    assert not any("26,844" in (f.value_a_str, f.value_b_str) and "68,425" in (f.value_a_str, f.value_b_str) for f in facts)
    assert not any(f.label == "basic" for f in facts)

    g19_sent = (
        "Apple\u2019s Services net sales increased by $40,733 million from fiscal 2021 to fiscal 2025, "
        "rising from $68,425 million in fiscal 2021 to $109,158 million in fiscal 2025."
    )
    res = verify_numbers_grounded(
        g19_sent,
        [f"{p21_income.header}\n{p21_income.text}", f"{p25_income.header}\n{p25_income.text}"],
        cited_chunks=[p21_income, p25_income],
    )
    assert res.is_verified is True


def test_computed_value_accepted_only_when_both_operands_in_cited_chunks() -> None:
    """Derived difference is accepted iff both operands appear in chunks that the sentence cites."""
    p21_rd = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="Apple Inc. | 10-K | FY2021 | Item 8",
        metadata_={"units": "(In millions)"},
        text="Operating expenses:\nResearch and development | $ 21,914 | $ 18,752",
    )
    p25_rd = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="Apple Inc. | 10-K | FY2025 | Item 8",
        metadata_={"units": "(In millions)"},
        text="Operating expenses:\nResearch and development | $ 34,550 | $ 31,370",
    )
    sent_with_operands = (
        "Apple's R&D expenses increased by $12,636 million from $21,914 million in fiscal 2021 "
        "to $34,550 million in fiscal 2025 (computed: 34,550 - 21,914 = 12,636)."
    )
    # Only one chunk cited -> missing operand in cited chunks -> rejected
    res_missing_cited = verify_numbers_grounded(
        sent_with_operands,
        [f"{p25_rd.header}\n{p25_rd.text}"],
        cited_chunks=[p25_rd],
    )
    assert res_missing_cited.is_verified is False

    # Both chunks cited -> accepted
    res_both_cited = verify_numbers_grounded(
        sent_with_operands,
        [f"{p21_rd.header}\n{p21_rd.text}", f"{p25_rd.header}\n{p25_rd.text}"],
        cited_chunks=[p21_rd, p25_rd],
    )
    assert res_both_cited.is_verified is True


def test_standalone_computed_diff_12636_without_operands_rejected() -> None:
    """A sentence stating $12,636 without operands or explicit (computed: ...) formula is rejected."""
    p21_rd = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="Apple Inc. | 10-K | FY2021 | Item 8",
        metadata_={"units": "(In millions)"},
        text="Operating expenses:\nResearch and development | $ 21,914 | $ 18,752",
    )
    p25_rd = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="Apple Inc. | 10-K | FY2025 | Item 8",
        metadata_={"units": "(In millions)"},
        text="Operating expenses:\nResearch and development | $ 34,550 | $ 31,370",
    )
    res_no_operands = verify_numbers_grounded(
        "Research and development increased by $12,636 million from fiscal 2021 to fiscal 2025.",
        [f"{p21_rd.header}\n{p21_rd.text}", f"{p25_rd.header}\n{p25_rd.text}"],
        cited_chunks=[p21_rd, p25_rd],
    )
    assert res_no_operands.is_verified is False
    assert "$12,636" in res_no_operands.unverified_numbers


def test_gross_margin_does_not_take_cost_of_sales_prefix() -> None:
    """Standalone Gross margin row immediately below Cost of sales keeps label 'gross margin'."""
    p21 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2021,
        header="Apple Inc. | 10-K | FY2021 | Item 8",
        metadata_={"units": "(In millions)"},
        text=(
            "Cost of sales:\n"
            "Products | $192,266\n"
            "Services | 20,715\n"
            "Total cost of sales | 212,981\n"
            "Gross margin | 152,836"
        ),
    )
    p25 = SimpleNamespace(
        company_ticker="AAPL",
        fiscal_year=2025,
        header="Apple Inc. | 10-K | FY2025 | Item 8",
        metadata_={"units": "(In millions)"},
        text=(
            "Cost of sales:\n"
            "Services | 26,844\n"
            "Gross margin | 195,201"
        ),
    )
    facts = compute_facts_for_passages([p21, p25])
    labels = {f.label for f in facts}
    assert "gross margin" in labels
    assert "cost of sales gross margin" not in labels
    assert any(f.label == "gross margin" and f.diff_str == "42,365" for f in facts)


def test_cross_company_computed_facts_question_metric_period_unit_and_cap() -> None:
    """Cross-company ComputedFacts pair only same-period, same-unit facts for question-named dev metrics (cap <= 6)."""
    # 1. G18 real column-order alignment: AMZN FY24 has 2022 | 2023 | 2024; GOOGL FY24 has 2023 | 2024 | ...
    p_amzn_24 = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2024,
        header="AMZN | 10-K | FY2024 | Item 8",
        metadata_={"units": "(in millions)"},
        text=(
            "2022 | 2023 | 2024\n"
            "Total net sales | 513,983 | 574,785 | 637,959\n"
            "Operating income | 12,248 | 36,852 | 68,593"
        ),
    )
    p_googl_24 = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2024,
        header="GOOGL | 10-K | FY2024 | Item 7",
        metadata_={"units": "(in millions)"},
        text=(
            "2023 | 2024 | $ Change | % Change\n"
            "Consolidated revenues | $307,394 | $350,018 | $42,624 | 14%\n"
            "Operating income | $84,293 | $112,390 | $28,097 | 33%"
        ),
    )
    # Revenue question -> ONLY revenue diff ($287,941), NOT operating income diff
    rev_facts = compute_facts_for_passages(
        [p_amzn_24, p_googl_24],
        question="Compare Amazon's and Alphabet's total revenue for 2024.",
    )
    assert len(rev_facts) == 1
    assert "(computed: 637,959 - 350,018 = 287,941)" in rev_facts[0].summary_line

    # 2. G77 R&D FY2025 ($61,087 vs $32,488 -> $28,599) + exclude off-metric revenue
    p_googl_25 = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2025,
        header="GOOGL | 10-K | FY2025 | Item 8",
        metadata_={"units": "(in millions)"},
        text="2023 | 2024 | 2025\nRevenues | $307,394 | $350,018 | $402,836\nResearch and development | 45,427 | 49,326 | 61,087",
    )
    p_msft_25 = SimpleNamespace(
        company_ticker="MSFT",
        fiscal_year=2025,
        header="MSFT | 10-K | FY2025 | Item 8",
        metadata_={"units": "(In millions)"},
        text="Year Ended June 30, | 2025 | 2024 | 2023\nTotal revenue | 281,724 | 245,122 | 211,915\nResearch and development | 32,488 | 29,510 | 27,195",
    )
    rd_facts = compute_facts_for_passages(
        [p_googl_25, p_msft_25],
        question="Compare Alphabet's and Microsoft's research and development expenses in 2025.",
    )
    assert len(rd_facts) == 1
    assert "(computed: 61,087 - 32,488 = 28,599)" in rd_facts[0].summary_line

    # 3. G74 segment cloud revenue ($128,725 AWS vs $58,705 Google Cloud -> $70,020)
    p_amzn_cloud = SimpleNamespace(
        company_ticker="AMZN",
        fiscal_year=2025,
        header="AMZN | 10-K | FY2025 | Item 7",
        metadata_={"units": "(in millions)"},
        text="2024 | 2025\nNet Sales:\nAWS | 107,556 | 128,725\nConsolidated | $637,959 | $716,924",
    )
    p_googl_cloud = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2025,
        header="GOOGL | 10-K | FY2025 | Item 7",
        metadata_={"units": "(in millions)"},
        text="2024 | 2025\nGoogle Cloud | 43,229 | 58,705\nTotal revenues | $350,018 | $402,836",
    )
    cloud_facts = compute_facts_for_passages(
        [p_amzn_cloud, p_googl_cloud],
        question="Compare AWS net sales and Alphabet's Google Cloud revenues in 2025.",
    )
    assert len(cloud_facts) == 1
    assert "(computed: 128,725 - 58,705 = 70,020)" in cloud_facts[0].summary_line

    # 4. Period mismatch (FY2023 vs FY2024) must NOT pair across companies
    p_msft_23 = SimpleNamespace(
        company_ticker="MSFT",
        fiscal_year=2023,
        header="MSFT | 10-K | FY2023",
        metadata_={"units": "(In millions)"},
        text="2023 | 2022\nOperating income | $88,523 | $83,383",
    )
    assert (
        compute_facts_for_passages(
            [p_amzn_24, p_msft_23],
            question="Compare Amazon's and Microsoft's operating income.",
        )
        == []
    )

    # 5. Unit mismatch (millions vs billions) must NOT pair across companies
    p_googl_bil = SimpleNamespace(
        company_ticker="GOOGL",
        fiscal_year=2024,
        header="GOOGL | 10-K | FY2024",
        text="(in billions)\nOperating income | $112.4 billion",
    )
    assert (
        compute_facts_for_passages(
            [p_amzn_24, p_googl_bil],
            question="Compare Amazon's and Alphabet's operating income.",
        )
        == []
    )

    # 6. Cap at most 6 facts per prompt even across 5 companies
    many_chunks = [
        SimpleNamespace(company_ticker=tkr, fiscal_year=2025, header=f"{tkr}", metadata_={"units": "(in millions)"}, text=f"Revenue | ${100000 + i * 1000:,}")
        for i, tkr in enumerate(["AAPL", "MSFT", "AMZN", "GOOGL", "NVDA"])
    ]
    capped = compute_facts_for_passages(many_chunks, question="Compare total revenue across all companies.")
    assert len(capped) <= 6


