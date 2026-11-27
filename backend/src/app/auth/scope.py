import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class AccessScope:
    """Represents the analyst or partner's coverage universe.

    Non-negotiable rule: Every retrieval query requires an AccessScope.
    Never retrieve first and filter after.
    """

    user_id: uuid.UUID
    role: str
    allowed_tickers: frozenset[str]

    def __post_init__(self) -> None:
        # Normalize tickers to uppercase
        normalized = frozenset(t.strip().upper() for t in self.allowed_tickers if t.strip())
        object.__setattr__(self, "allowed_tickers", normalized)
        object.__setattr__(self, "role", self.role.strip().lower())

    def allows_ticker(self, ticker: str) -> bool:
        """Check whether a ticker is within the analyst's coverage."""
        if self.is_unrestricted:
            return True
        return ticker.strip().upper() in self.allowed_tickers

    @property
    def is_unrestricted(self) -> bool:
        """Partners and admins can see all companies."""
        return self.role in {"partner", "admin"}

    def coverage_hash(self) -> str:
        """Deterministic hash of coverage for scope-aware caching."""
        if self.is_unrestricted:
            payload = f"role:{self.role}:all"
        else:
            sorted_tickers = ",".join(sorted(self.allowed_tickers))
            payload = f"role:{self.role}:tickers:{sorted_tickers}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def from_db_profile(
        cls,
        *,
        user_id: uuid.UUID,
        role: str,
        allowed_tickers: frozenset[str],
    ) -> "AccessScope":
        """Canonical constructor exclusively for verified DB-loaded profile/coverage rows."""
        normalized_role = role.strip().lower()
        if normalized_role in {"partner", "admin"}:
            return cls(user_id=user_id, role=normalized_role, allowed_tickers=frozenset())
        return cls(user_id=user_id, role=normalized_role or "analyst", allowed_tickers=allowed_tickers)

    def narrow_to_tickers(self, tickers: Iterable[str]) -> "AccessScope":
        """Return a strict-subset AccessScope restricted to `tickers`.

        Never widens coverage: rejects empty targets or any ticker disallowed by `self`
        with PermissionError, and sets `role="analyst"` so SQL always applies an explicit
        company_ticker filter even when the caller is an unrestricted partner or admin.
        """
        requested = frozenset(t.strip().upper() for t in tickers if t and t.strip())
        if not requested:
            raise PermissionError("Cannot narrow AccessScope to an empty ticker set.")
        disallowed = sorted(t for t in requested if not self.allows_ticker(t))
        if disallowed:
            raise PermissionError(
                f"AccessScope denies ticker(s): {', '.join(disallowed)}."
            )
        return AccessScope(
            user_id=self.user_id,
            role="analyst",
            allowed_tickers=requested,
        )


def narrow_scope_for_subquery(scope: AccessScope, ticker: str) -> AccessScope:
    """Narrow `scope` to a single allowed ticker for isolated SQL sub-query retrieval."""
    if scope is None:
        raise PermissionError("AccessScope is strictly required to narrow sub-query scope.")
    cleaned = (ticker or "").strip().upper()
    if not cleaned:
        raise PermissionError("Sub-query ticker is required for AccessScope narrowing.")
    return scope.narrow_to_tickers((cleaned,))
