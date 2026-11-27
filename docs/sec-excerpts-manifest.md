# Committed SEC Excerpts & CI Test Fixtures Manifest

Per Rule 6 in `AGENTS.md` and Decision D6 in `docs/industry-plan.md`, full SEC filings are strictly gitignored in `data/downloads/`. To enable hermetic offline unit testing, ingestion regression guards, and CI validator replay, a strictly bounded set of public SEC excerpts and pre-computed fixtures are committed under `backend/tests/fixtures/`.

**Global Size Ceiling:** 3.0 MB  
**Current Total Footprint:** 1.70 MB (1,785,131 bytes)

---

## Catalog of Committed Excerpts & Fixtures

| Relative Path | Format | Size (bytes) | Fiscal Source | Purpose / Scope |
| :--- | :---: | :---: | :---: | :--- |
| `backend/tests/fixtures/apple_10k_mda_pages21_25_fixture.html` | HTML | 107,704 (~105 KB) | AAPL FY2025 10-K (pp. 21–25) | MD&A table parsing, Item 7 parsing, printed page numbering tests |
| `backend/tests/fixtures/apple_10k_page42_fixture.html` | HTML | 46,040 (~45 KB) | AAPL FY2025 10-K (p. 42) | Multi-column financial statement table parsing, Note 2 test |
| `backend/tests/fixtures/msft_10k_fy2022_page2_fixture.html` | HTML | 89,228 (~87 KB) | MSFT FY2022 10-K (p. 2) | Microsoft plain `<p>` centered footer printed page extraction test |
| `backend/tests/fixtures/amzn_10k_page25_fixture.html` | HTML | 29,260 (~29 KB) | AMZN FY2024 10-K (p. 25) | Amazon centered `<span>` footer printed page extraction test |
| `backend/tests/fixtures/nvda_10k_page80_fixture.html` | HTML | 39,217 (~38 KB) | NVDA FY2025 10-K (p. 80) | NVIDIA centered `<span>` footer and customer concentration table test |
| `backend/tests/fixtures/googl_10k_page35_fixture.html` | HTML | 21,304 (~21 KB) | GOOGL FY2023 10-K (p. 35) | Alphabet centered `<span>` footer and revenues table test |
| `backend/tests/fixtures/ci_fixture_metadata.json` | JSON | 873 | None | SHA-256 hashes of the 4 ingestion files (`parser.py`, `chunker.py`, `pipeline.py`, `embed.py`) for shallow CI guard |
| `backend/tests/fixtures/ci_chunks.json.gz` | Gzip JSON | 155,337 (~152 KB) | AAPL FY2025 (187 chunks) + AAPL FY2021 (1 chunk) + AMZN FY2024 (265 chunks) | Bounded 453-chunk offline dataset for pgvector test container |
| `backend/tests/fixtures/ci_embeddings.bin.gz` | Gzip Binary | 1,285,264 (~1.23 MB) | AAPL FY2025 + AAPL FY2021 + AMZN FY2024 | $453 \times 1,536$ `float16` pre-computed vectors packed via Python stdlib `struct` |
| `backend/tests/fixtures/ci_replay_fixture.json` | JSON | 1,737 (~1.7 KB) | AAPL FY2025, AMZN FY2024, AAPL FY2021 | Offline validator replay answers and `chunk_ids` referencing `ci_chunks.json.gz` for G01, G03, G04, G16 |
| `backend/tests/fixtures/ci_query_vectors.bin.gz` | Gzip Binary | 8,567 (~8.4 KB) | AAPL FY2025, AMZN FY2024 | $3 \times 1,536$ `float16` pre-computed query vectors for hermetic Recall@1/3/5 evaluation (G01, G03, G04) |
| `backend/tests/fixtures/ci_query_vectors.json` | JSON | 600 | AAPL FY2025, AMZN FY2024 | Metadata and gold chunk IDs for hermetic Recall@1/3/5 evaluation (G01, G03, G04) |

---

## Verification & Maintenance

- **Regeneration Command:**
  ```bash
  uv run python scripts/export_ci_fixtures.py
  ```
- **Size Audit Command:**
  ```bash
  python -c "import os; p='backend/tests/fixtures'; print(f'Total: {sum(os.path.getsize(os.path.join(p, f)) for f in os.listdir(p)):,} bytes')"
  ```
- **Invariance Rule:** No new SEC filings or full documents may be added. Additions to fixtures require updating this manifest and must remain under the 3.0 MB total size limit.

---

## Known Exhibit Parser Leftovers

- **AMZN FY2021 Item 16 (p. 73):** Accession `0001018724-22-000005`, printed page 73 contains a single-row exhibit table (`Exhibit 104`: `"The cover page from the Company’s Annual Report on Form 10-K for the year ended December 31, 2021, formatted in iXBRL (included as Exhibit 101)."`). This remains unflagged across the 25-filing corpus because `is_exhibit_index_table` requires $\ge 3$ rows matching exhibit signatures to protect substantive 1- or 2-row financial statement footnotes and tables from false-positive drops.
