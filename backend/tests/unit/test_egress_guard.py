"""Unit tests for gateway egress guard and credential masking."""

import pytest

from app.core.config import settings
from app.core.security import assert_egress_allowed, mask_credential
from app.ingestion.embed import EmbeddingClient


def test_egress_requires_flag_with_no_default() -> None:
    """assert_egress_allowed requires is_public_data argument with no default."""
    with pytest.raises(TypeError):
        assert_egress_allowed()  # type: ignore[call-arg]


def test_egress_allowed_for_public_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """Public SEC data is permitted regardless of whether base URL is third-party, OpenAI, or proxy."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example/api/v1")
    assert_egress_allowed(is_public_data=True)

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")
    assert_egress_allowed(is_public_data=True)

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", None)
    assert_egress_allowed(is_public_data=True)

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com.evil.example/v1")
    assert_egress_allowed(is_public_data=True)


def test_egress_forbidden_for_non_public_data_on_third_party(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-public or private data must be strictly refused on unverified gateways."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://proxy.example/api/v1")
    with pytest.raises(PermissionError) as exc_info:
        assert_egress_allowed(is_public_data=False)
    assert "Refusing to send non-public data" in str(exc_info.value)
    assert "api.openai.com" in str(exc_info.value)


def test_egress_forbidden_for_exact_hostname_bypass_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exact hostname check must block subdomains, prefix/suffix exploits, and path injection."""
    # Suffix attack (api.openai.com.evil.example)
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com.evil.example/v1")
    with pytest.raises(PermissionError):
        assert_egress_allowed(is_public_data=False)

    # Substring in path attack (evil.example/api.openai.com)
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://evil.example/api.openai.com/v1")
    with pytest.raises(PermissionError):
        assert_egress_allowed(is_public_data=False)

    # Subdomain attack (evil.api.openai.com)
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://evil.api.openai.com/v1")
    with pytest.raises(PermissionError):
        assert_egress_allowed(is_public_data=False)


def test_egress_allowed_for_non_public_data_on_direct_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-public data is allowed if base URL hostname exactly matches api.openai.com or is None (default)."""
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://api.openai.com/v1")
    assert_egress_allowed(is_public_data=False)

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://API.OPENAI.COM/v1")
    assert_egress_allowed(is_public_data=False)

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", None)
    assert_egress_allowed(is_public_data=False)

    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "")
    assert_egress_allowed(is_public_data=False)


def test_credential_masking(monkeypatch: pytest.MonkeyPatch) -> None:
    """API keys and secrets must never be exposed."""
    secret = "imt-City-supersecret-token-12345"
    masked = mask_credential(secret)
    assert masked == "***"
    assert "imt" not in masked
    assert "12345" not in masked

    # Ensure client masks the configured secret even in CI environments with no .env
    monkeypatch.setattr(settings, "OPENAI_API_KEY", secret)
    client = EmbeddingClient()
    client_repr = repr(client)
    assert secret not in client_repr
    assert "***" in client_repr
