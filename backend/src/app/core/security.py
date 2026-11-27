"""Security, egress guards, and credential masking.

Implements gateway egress restrictions per project decisions.
"""

from __future__ import annotations

import urllib.parse

from app.core.config import settings


def assert_egress_allowed(is_public_data: bool) -> None:
    """Guard ensuring non-public data is never routed through an unverified third-party gateway.

    Gateway Decision (2026-11-22):
    - Unverified third-party proxy gateways are permitted ONLY for public SEC filing data.
    - Non-public or private data is strictly forbidden through unverified third-party gateways.
    - If data is non-public, the base URL hostname must exactly match 'api.openai.com' (or be empty/None).
    - Substring matches (e.g. api.openai.com.evil.example or evil.example/api.openai.com) are strictly rejected.
    - Every outbound path (generation, embeddings, re-ranker, Langfuse) must call this guard.
    - API keys and credentials are never printed or logged in whole or in part.
    """
    if not is_public_data:
        raw_url = (settings.OPENAI_BASE_URL or "").strip()
        if raw_url:
            parsed = urllib.parse.urlparse(raw_url)
            hostname = (parsed.hostname or "").lower()
            if hostname != "api.openai.com":
                raise PermissionError(
                    "Refusing to send non-public data through unverified third-party gateway. "
                    "Egress for non-public data is strictly restricted to direct api.openai.com."
                )


def mask_credential(secret: str | None) -> str:
    """Mask credentials so that keys are never exposed in logs, reprs, or error traces."""
    if not secret:
        return ""
    return "***"
