"""Update analyst company coverage and optional role cleanly with audit logging.

Usage:
  uv run python scripts/set_coverage.py --user-id <uuid> --tickers AAPL,MSFT [--role analyst]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

BACKEND_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = BACKEND_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from app.audit.logger import write_audit_event
from app.db.engine import async_session_maker
from app.db.models import AnalystCoverage, Company, Profile

ALLOWED_ROLES = frozenset({"analyst", "partner", "admin"})


def parse_tickers(raw_tickers: str) -> list[str]:
    seen: list[str] = []
    for tok in raw_tickers.split(","):
        cleaned = tok.strip().upper()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


async def set_user_coverage(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    tickers: Sequence[str],
    role: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> list[str]:
    """Replace AnalystCoverage rows for user_id and record an immutable audit_log event."""
    profile = await session.get(Profile, user_id)
    if profile is None:
        raise ValueError(f"Profile '{user_id}' does not exist.")

    previous_tickers = sorted(
        str(t).upper()
        for t in (
            await session.execute(
                select(AnalystCoverage.company_ticker).where(
                    AnalystCoverage.profile_id == user_id
                )
            )
        ).scalars().all()
    )

    clean_tickers = [t.strip().upper() for t in tickers if t.strip()]
    if clean_tickers:
        rows = (
            await session.execute(select(Company.ticker).where(Company.ticker.in_(clean_tickers)))
        ).scalars().all()
        known = {str(t).upper() for t in rows}
        unknown = sorted(set(clean_tickers) - known)
        if unknown:
            raise ValueError(f"Unknown company ticker(s): {unknown}")

    if role is not None:
        norm_role = role.strip().lower()
        if norm_role not in ALLOWED_ROLES:
            raise ValueError(f"Invalid role '{role}'; expected one of {sorted(ALLOWED_ROLES)}.")
        profile.role = norm_role

    await session.execute(delete(AnalystCoverage).where(AnalystCoverage.profile_id == user_id))
    for ticker in clean_tickers:
        session.add(AnalystCoverage(profile_id=user_id, company_ticker=ticker))

    await write_audit_event(
        session,
        actor_id=actor_id,
        action="coverage_updated",
        target_type="profile",
        target_id=str(user_id),
        metadata={
            "role": profile.role,
            "previous_tickers": previous_tickers,
            "new_tickers": clean_tickers,
        },
    )
    return clean_tickers


async def _async_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replace a user's company coverage list.")
    parser.add_argument("--user-id", required=True, help="Target user UUID in profiles")
    parser.add_argument(
        "--tickers",
        required=True,
        help="Comma-separated ticker list (empty string clears analyst coverage)",
    )
    parser.add_argument(
        "--role",
        default=None,
        choices=sorted(ALLOWED_ROLES),
        help="Optional new role for the profile",
    )
    parser.add_argument("--actor-id", default=None, help="Optional admin UUID for audit_log")
    args = parser.parse_args(argv)

    target_uuid = uuid.UUID(args.user_id)
    actor_uuid = uuid.UUID(args.actor_id) if args.actor_id else None
    tickers = parse_tickers(args.tickers)

    async with async_session_maker() as session, session.begin():
        assigned = await set_user_coverage(
            session,
            user_id=target_uuid,
            tickers=tickers,
            role=args.role,
            actor_id=actor_uuid,
        )

    print(f"Updated coverage for user_id={target_uuid}: {assigned}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_async_main()))
