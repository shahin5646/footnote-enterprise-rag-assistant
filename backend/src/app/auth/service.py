"""Invite-only authentication, email-domain checks, and DB coverage scope loading."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any

import httpx
import jwt
from fastapi import Depends, Header, HTTPException, status
from jwt import InvalidTokenError, PyJWK
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.scope import AccessScope
from app.core.config import settings
from app.db.engine import get_read_db
from app.db.models import AnalystCoverage, Profile

_JWKS_CACHE_TTL_SECONDS = 300.0


@dataclass
class _JwksCache:
    """In-memory TTL cache for Supabase public JWKS signing keys."""

    base_url: str = ""
    keys_by_kid: dict[str, dict[str, Any]] = field(default_factory=dict)
    expires_at: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


_JWKS_CACHE = _JwksCache()


class AuthVerificationError(PermissionError):
    """Raised when JWT signature, expiry, email domain, or invite status fails."""

    def __init__(self, message: str, *, status_code: int = status.HTTP_401_UNAUTHORIZED) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class AuthenticatedClaims:
    """Verified Supabase JWT identity claims prior to DB coverage lookup."""

    user_id: uuid.UUID
    email: str


def parse_allowed_email_domains(domains_csv: str | None = None) -> frozenset[str]:
    """Parse comma-separated firm email domains into lowercase frozenset."""
    raw = settings.ALLOWED_EMAIL_DOMAINS if domains_csv is None else domains_csv
    return frozenset(part.strip().lower() for part in (raw or "").split(",") if part.strip())


def is_email_domain_allowed(
    email: str,
    *,
    allowed_domains_csv: str | None = None,
) -> bool:
    """Check whether an email belongs to an allowed firm domain."""
    normalized = (email or "").strip().lower()
    if "@" not in normalized or normalized.count("@") != 1:
        return False
    local, domain = normalized.split("@", 1)
    if not local or not domain or "." not in domain:
        return False

    allowed = parse_allowed_email_domains(allowed_domains_csv)
    if not allowed:
        return False
    return domain in allowed


def reset_jwks_cache() -> None:
    """Clear the cached Supabase JWKS keys (for tests and key rotation checks)."""
    _JWKS_CACHE.base_url = ""
    _JWKS_CACHE.keys_by_kid = {}
    _JWKS_CACHE.expires_at = 0.0


async def fetch_supabase_jwks(
    supabase_url: str | None = None,
    *,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch and cache Supabase Auth ES256 public JWKS keys asynchronously."""
    base_url = (settings.SUPABASE_URL if supabase_url is None else supabase_url).strip().rstrip("/")
    if not base_url:
        raise AuthVerificationError("Supabase URL is not configured for JWT verification.")

    now = time.monotonic()
    if (
        not force_refresh
        and _JWKS_CACHE.base_url == base_url
        and _JWKS_CACHE.keys_by_kid
        and now < _JWKS_CACHE.expires_at
    ):
        return _JWKS_CACHE.keys_by_kid

    async with _JWKS_CACHE.lock:
        now_locked = time.monotonic()
        if (
            not force_refresh
            and _JWKS_CACHE.base_url == base_url
            and _JWKS_CACHE.keys_by_kid
            and now_locked < _JWKS_CACHE.expires_at
        ):
            return _JWKS_CACHE.keys_by_kid

        jwks_url = f"{base_url}/auth/v1/.well-known/jwks.json"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(jwks_url)
                resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthVerificationError("Unable to fetch authentication signing keys.") from exc

        raw_keys = body.get("keys") if isinstance(body, dict) else None
        if not isinstance(raw_keys, list):
            raise AuthVerificationError("Invalid JWKS response from authentication provider.")

        parsed: dict[str, dict[str, Any]] = {}
        for item in raw_keys:
            if isinstance(item, dict):
                kid = item.get("kid")
                if isinstance(kid, str) and kid.strip():
                    parsed[kid] = item

        if not parsed:
            raise AuthVerificationError("Authentication provider returned no signing keys.")

        _JWKS_CACHE.base_url = base_url
        _JWKS_CACHE.keys_by_kid = parsed
        _JWKS_CACHE.expires_at = time.monotonic() + _JWKS_CACHE_TTL_SECONDS
        return parsed


def verify_supabase_jwt(
    token: str,
    *,
    jwt_secret: str | None = None,
    jwks_keys: dict[str, dict[str, Any]] | None = None,
    allowed_domains_csv: str | None = None,
    now_epoch: float | None = None,
) -> AuthenticatedClaims:
    """Verify Supabase JWT (HS256 or ES256 JWKS) and enforce invite-only email rules."""
    parts = (token or "").strip().split(".")
    if len(parts) != 3:
        raise AuthVerificationError("Malformed bearer token.")

    try:
        header = jwt.get_unverified_header(token)
    except InvalidTokenError as exc:
        raise AuthVerificationError("Invalid JWT encoding.") from exc

    alg = header.get("alg")
    if alg == "HS256":
        secret = (settings.SUPABASE_JWT_SECRET if jwt_secret is None else jwt_secret).strip()
        if not secret:
            raise AuthVerificationError("Authentication secret is not configured.")
        verification_key: Any = secret
        allowed_algs = ["HS256"]
    elif alg == "ES256":
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise AuthVerificationError("ES256 JWT missing key identifier.")
        jwk_dict = (jwks_keys or {}).get(kid)
        if not isinstance(jwk_dict, dict) or jwk_dict.get("kty") != "EC":
            raise AuthVerificationError("Unknown JWT signing key.")
        try:
            verification_key = PyJWK.from_dict(jwk_dict, algorithm="ES256").key
        except InvalidTokenError as exc:
            raise AuthVerificationError("Invalid JWT signing key.") from exc
        allowed_algs = ["ES256"]
    else:
        raise AuthVerificationError("Unsupported JWT signing algorithm.")

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            verification_key,
            algorithms=allowed_algs,
            options={"verify_signature": True, "verify_exp": False, "verify_aud": False},
        )
    except InvalidTokenError as exc:
        raise AuthVerificationError("Invalid JWT signature.") from exc

    exp = payload.get("exp")
    now = time.time() if now_epoch is None else now_epoch
    if not isinstance(exp, int | float) or now >= float(exp):
        raise AuthVerificationError("Expired authentication token.")

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise AuthVerificationError("Token missing subject claim.")
    try:
        user_id = uuid.UUID(sub)
    except ValueError as exc:
        raise AuthVerificationError("Token subject is not a valid UUID.") from exc

    email = payload.get("email")
    if not isinstance(email, str) or not email.strip():
        raise AuthVerificationError("Token missing email claim.", status_code=status.HTTP_403_FORBIDDEN)

    if "email_confirmed_at" in payload and payload["email_confirmed_at"] is None:
        raise AuthVerificationError(
            "Invited account email is not confirmed.",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    if not is_email_domain_allowed(email, allowed_domains_csv=allowed_domains_csv):
        raise AuthVerificationError(
            "Access is invite-only and restricted to approved firm email domains.",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    return AuthenticatedClaims(user_id=user_id, email=email.strip().lower())


async def load_access_scope(session: AsyncSession, *, user_id: uuid.UUID) -> AccessScope:
    """Load an invited user's role and ticker coverage directly from Postgres on every request.

    Fail closed: uninvited users with no row in `profiles` are rejected.
    """
    profile_res = await session.execute(select(Profile).where(Profile.id == user_id))
    profile = profile_res.scalar_one_or_none()
    if profile is None:
        raise AuthVerificationError(
            "Invite-only access denied: no user profile provisioned.",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    role = (profile.role or "").strip().lower()
    if role in {"partner", "admin"}:
        return AccessScope.from_db_profile(user_id=user_id, role=role, allowed_tickers=frozenset())

    cov_res = await session.execute(
        select(AnalystCoverage.company_ticker).where(AnalystCoverage.profile_id == user_id)
    )
    tickers = frozenset(str(row).strip().upper() for row in cov_res.scalars().all() if row)
    return AccessScope.from_db_profile(user_id=user_id, role=role or "analyst", allowed_tickers=tickers)


async def get_current_scope(
    authorization: Annotated[str | None, Header()] = None,
    session: Annotated[AsyncSession, Depends(get_read_db)] = ...,  # type: ignore[assignment]
) -> AccessScope:
    """FastAPI dependency validating Bearer JWT and loading request AccessScope from read DB."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer authorization token.",
        )
    token = authorization[7:].strip()
    try:
        try:
            header = jwt.get_unverified_header(token)
        except InvalidTokenError as exc:
            raise AuthVerificationError("Invalid JWT encoding.") from exc

        jwks_keys: dict[str, dict[str, Any]] | None = None
        if header.get("alg") == "ES256":
            jwks_keys = await fetch_supabase_jwks()
            kid = header.get("kid")
            if isinstance(kid, str) and kid.strip() and kid not in jwks_keys:
                jwks_keys = await fetch_supabase_jwks(force_refresh=True)

        claims = verify_supabase_jwt(token, jwks_keys=jwks_keys)
        return await load_access_scope(session, user_id=claims.user_id)
    except AuthVerificationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
