"""SEC EDGAR API client with descriptive User-Agent and <=10 req/s rate limiting (§12, backend rules)."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx

from app.core.config import settings

MIN_EDGAR_INTERVAL_SECONDS = 0.125  # 8 req/s max (strictly under SEC 10 req/s cap)

_PLACEHOLDER_UA_SNIPPETS = ("example.com", "user-agent", "replace-me", "changeme")


@dataclass(frozen=True)
class EdgarFilingCandidate:
    """Normalized SEC filing entry parsed from data.sec.gov/submissions JSON."""

    ticker: str
    cik: str
    form: str
    accession: str
    filing_date: date
    period_end: date
    fiscal_year: int
    primary_document: str
    source_url: str
    is_amendment: bool = False


def validate_edgar_user_agent(user_agent: str | None = None) -> str:
    """Ensure SEC EDGAR User-Agent identifies app and contact email per SEC fair-access rules."""
    ua = (settings.EDGAR_USER_AGENT if user_agent is None else user_agent).strip()
    if not ua or "@" not in ua:
        raise ValueError(
            "EDGAR_USER_AGENT must include a descriptive application/name and contact email address."
        )
    low = ua.lower()
    if any(bad in low for bad in _PLACEHOLDER_UA_SNIPPETS):
        raise ValueError(
            f"EDGAR_USER_AGENT '{ua}' contains a placeholder value; configure a real contact address."
        )
    return ua


def build_edgar_archive_url(cik: str, accession: str, primary_document: str) -> str:
    """Build canonical SEC EDGAR Archives document URL."""
    cik_int = int(re.sub(r"\D", "", cik))
    acc_clean = accession.replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_clean}/{primary_document}"


def parse_submissions_for_filings(
    submissions_json: dict[str, Any],
    *,
    ticker: str,
    cik: str,
    forms: Sequence[str] = ("10-K", "10-Q", "10-K/A"),
    min_fiscal_year: int | None = None,
) -> list[EdgarFilingCandidate]:
    """Parse SEC submissions JSON recent filings into typed EdgarFilingCandidate records."""
    allowed_forms = {f.strip().upper() for f in forms}
    recent = ((submissions_json.get("filings") or {}).get("recent")) or {}
    form_list = recent.get("form") or []
    acc_list = recent.get("accessionNumber") or []
    fdate_list = recent.get("filingDate") or []
    rdate_list = recent.get("reportDate") or []
    doc_list = recent.get("primaryDocument") or []

    candidates: list[EdgarFilingCandidate] = []
    n = min(len(form_list), len(acc_list), len(fdate_list), len(doc_list))
    for i in range(n):
        raw_form = str(form_list[i] or "").strip().upper()
        if raw_form not in allowed_forms:
            continue

        accession = str(acc_list[i] or "").strip()
        fdate_str = str(fdate_list[i] or "").strip()
        rdate_str = str(rdate_list[i] if i < len(rdate_list) else "" or "").strip()
        primary_doc = str(doc_list[i] or "").strip()
        if not (accession and fdate_str and primary_doc):
            continue

        filing_dt = date.fromisoformat(fdate_str)
        period_dt = date.fromisoformat(rdate_str) if rdate_str else filing_dt
        fiscal_year = period_dt.year
        if min_fiscal_year is not None and fiscal_year < min_fiscal_year:
            continue

        candidates.append(
            EdgarFilingCandidate(
                ticker=ticker.upper(),
                cik=str(cik).zfill(10),
                form=raw_form,
                accession=accession,
                filing_date=filing_dt,
                period_end=period_dt,
                fiscal_year=fiscal_year,
                primary_document=primary_doc,
                source_url=build_edgar_archive_url(cik, accession, primary_doc),
                is_amendment=raw_form.endswith("/A"),
            )
        )
    return candidates


class EdgarClient:
    """Rate-limited SEC EDGAR async HTTP client (strictly < 10 requests/sec)."""

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        min_interval_seconds: float = MIN_EDGAR_INTERVAL_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.user_agent = validate_edgar_user_agent(user_agent)
        self.min_interval_seconds = min_interval_seconds
        self._http_client = http_client
        self._clock = clock
        self._sleep_fn = sleep_fn
        self._last_request_at: float | None = None

    async def _throttle(self) -> None:
        now = self._clock()
        if self._last_request_at is not None:
            elapsed = now - self._last_request_at
            if elapsed < self.min_interval_seconds:
                await self._sleep_fn(self.min_interval_seconds - elapsed)
        self._last_request_at = self._clock()

    async def _get(self, url: str, accept: str) -> httpx.Response:
        await self._throttle()
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        own_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=30.0)
        try:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            return resp
        finally:
            if own_client:
                await client.aclose()

    async def fetch_company_submissions(self, cik: str) -> dict[str, Any]:
        """Fetch SEC submissions metadata JSON for a company CIK."""
        padded = re.sub(r"\D", "", cik).zfill(10)
        url = f"https://data.sec.gov/submissions/CIK{padded}.json"
        resp = await self._get(url, "application/json")
        return resp.json()

    async def download_filing_bytes(self, source_url: str) -> bytes:
        """Download raw filing HTML bytes from SEC EDGAR Archives."""
        resp = await self._get(source_url, "text/html,application/xhtml+xml,application/xml")
        return resp.content
