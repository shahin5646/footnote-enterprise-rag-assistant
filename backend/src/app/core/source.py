"""Data source classification and public data derivation.

Enforces Rule 1 and Gateway Policy: is_public_data must be derived from
provenance (e.g. SEC EDGAR filing metadata), never hardcoded as a boolean literal.
"""

from __future__ import annotations

from typing import Any


def derive_is_public_data(
    *,
    source_type: str | None = None,
    source_url: str | None = None,
    form: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> bool:
    """Derive whether data is public based on source provenance.

    SEC EDGAR filings (Forms 10-K, 10-Q, 8-K) are statutory public disclosures.
    Internal analyst notes, chat histories, and client-specific data are private.
    """
    if metadata and "is_public" in metadata:
        return bool(metadata["is_public"])

    if source_url and ("sec.gov" in source_url.lower() or "edgar" in source_url.lower()):
        return True

    if form and form.strip().upper() in {
        "10-K",
        "10-Q",
        "8-K",
        "10-K/A",
        "10-Q/A",
        "S-1",
        "20-F",
    }:
        return True

    return bool(
        source_type
        and source_type.strip().lower()
        in {
            "sec_edgar",
            "sec_filing",
            "edgar",
            "public_filing",
        }
    )
