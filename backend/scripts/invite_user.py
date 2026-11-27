"""Invite-only user onboarding CLI script (Architecture §12, §8b).

Public sign-up is disabled on Supabase Auth. Admins run this script to:
1. Enforce the ALLOWED_EMAIL_DOMAINS email-domain allowlist before touching Auth.
2. Call Supabase Auth Admin API (/auth/v1/invite) using SUPABASE_SERVICE_ROLE_KEY.
3. Upsert the user's Profile (role) and AnalystCoverage (tickers) inside Postgres.
4. Append an immutable audit_log entry recording actor/action/target/tickers (no secrets).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app.audit.logger import write_audit_event
from app.core.config import settings
from app.db.engine import async_session_maker
from app.db.models import AnalystCoverage, Company, Profile

ALLOWED_ROLES = frozenset({"analyst", "partner", "admin"})


def parse_allowed_domains(raw_domains: str) -> set[str]:
    """Parse comma-separated allowed email domains in lowercase."""
    return {d.strip().lower().lstrip("@") for d in raw_domains.split(",") if d.strip()}


def validate_email_domain(email: str, allowed_domains_raw: str | None = None) -> str:
    """Validate email format and enforce ALLOWED_EMAIL_DOMAINS allowlist."""
    cleaned = email.strip().lower()
    if "@" not in cleaned or cleaned.startswith("@") or cleaned.endswith("@"):
        raise ValueError(f"Invalid email address: '{email}'")
    domain = cleaned.rsplit("@", 1)[1]
    raw = settings.ALLOWED_EMAIL_DOMAINS if allowed_domains_raw is None else allowed_domains_raw
    allowed = parse_allowed_domains(raw)
    if not allowed:
        raise ValueError("ALLOWED_EMAIL_DOMAINS is empty; refusing unguarded invite.")
    if domain not in allowed:
        raise ValueError(
            f"Email domain '{domain}' is outside ALLOWED_EMAIL_DOMAINS ({sorted(allowed)})."
        )
    return cleaned


def validate_role(role: str) -> str:
    norm = role.strip().lower()
    if norm not in ALLOWED_ROLES:
        raise ValueError(f"Invalid role '{role}'; expected one of {sorted(ALLOWED_ROLES)}.")
    return norm


def parse_tickers(raw_tickers: str | None) -> list[str]:
    if not raw_tickers:
        return []
    seen: list[str] = []
    for tok in raw_tickers.split(","):
        cleaned = tok.strip().upper()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


async def invite_supabase_user(
    email: str,
    *,
    supabase_url: str | None = None,
    service_role_key: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> uuid.UUID:
    """Invite user via Supabase Auth Admin API and return their auth.users UUID."""
    base_url = (supabase_url or settings.SUPABASE_URL).strip().rstrip("/")
    key = (service_role_key or settings.SUPABASE_SERVICE_ROLE_KEY).strip()
    if not base_url or not key:
        raise ValueError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured.")

    endpoint = f"{base_url}/auth/v1/invite"
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }

    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=15.0)
    try:
        resp = await client.post(endpoint, json={"email": email}, headers=headers)
        resp.raise_for_status()
        payload: dict[str, Any] = resp.json()
    finally:
        if own_client:
            await client.aclose()

    raw_id = payload.get("id") or (payload.get("user") or {}).get("id")
    if not raw_id:
        raise RuntimeError("Supabase invite response did not include a user ID.")
    return uuid.UUID(str(raw_id))


async def provision_invited_profile(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    role: str,
    tickers: Sequence[str],
    actor_id: uuid.UUID | None = None,
) -> list[str]:
    """Validate tickers against companies, upsert Profile + AnalystCoverage, and log audit event."""
    norm_role = validate_role(role)
    clean_tickers = [t.strip().upper() for t in tickers if t.strip()]

    if clean_tickers:
        rows = (
            await session.execute(select(Company.ticker).where(Company.ticker.in_(clean_tickers)))
        ).scalars().all()
        known = {str(t).upper() for t in rows}
        unknown = sorted(set(clean_tickers) - known)
        if unknown:
            raise ValueError(f"Unknown company ticker(s): {unknown}")

    profile = await session.get(Profile, user_id)
    if profile is None:
        profile = Profile(id=user_id, role=norm_role)
        session.add(profile)
    else:
        profile.role = norm_role

    await session.execute(delete(AnalystCoverage).where(AnalystCoverage.profile_id == user_id))
    for ticker in clean_tickers:
        session.add(AnalystCoverage(profile_id=user_id, company_ticker=ticker))

    await write_audit_event(
        session,
        actor_id=actor_id,
        action="user_invited",
        target_type="profile",
        target_id=str(user_id),
        metadata={"role": norm_role, "tickers": clean_tickers},
    )
    return clean_tickers


async def _async_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Invite a Footnote user and provision coverage.")
    parser.add_argument("--email", required=True, help="Corporate email address to invite")
    parser.add_argument(
        "--role",
        default="analyst",
        choices=sorted(ALLOWED_ROLES),
        help="Profile role (default: analyst)",
    )
    parser.add_argument(
        "--tickers",
        default="",
        help="Comma-separated company tickers to assign (e.g. AAPL,MSFT)",
    )
    parser.add_argument(
        "--actor-id",
        default=None,
        help="Optional admin UUID recorded in audit_log",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs without calling Supabase or writing DB rows",
    )
    args = parser.parse_args(argv)

    email = validate_email_domain(args.email)
    role = validate_role(args.role)
    tickers = parse_tickers(args.tickers)
    actor_uuid = uuid.UUID(args.actor_id) if args.actor_id else None

    if args.dry_run:
        print(f"[DRY RUN] Verified email domain for {email} (role={role}, tickers={tickers})")
        return 0

    user_id = await invite_supabase_user(email)
    async with async_session_maker() as session, session.begin():
        assigned = await provision_invited_profile(
            session,
            user_id=user_id,
            role=role,
            tickers=tickers,
            actor_id=actor_uuid,
        )

    print(f"Invited user_id={user_id} role={role} coverage={assigned}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_async_main()))
