"""Auth, AccessScope, and invite-only coverage loader exports."""

from app.auth.scope import AccessScope
from app.auth.service import (
    AuthenticatedClaims,
    AuthVerificationError,
    get_current_scope,
    is_email_domain_allowed,
    load_access_scope,
    verify_supabase_jwt,
)

__all__ = [
    "AccessScope",
    "AuthVerificationError",
    "AuthenticatedClaims",
    "get_current_scope",
    "is_email_domain_allowed",
    "load_access_scope",
    "verify_supabase_jwt",
]
