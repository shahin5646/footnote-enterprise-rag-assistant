from sqlalchemy import false, true
from sqlalchemy.sql.elements import ColumnElement

from app.auth.scope import AccessScope
from app.db.models import Chunk


def build_scope_filter(scope: AccessScope) -> ColumnElement[bool]:
    """Single filter builder for all retrieval paths.

    Non-negotiable rule: retrieval/scope_filter.py builds the filter for
    vector queries, keyword queries, table expansion, and the source endpoint.
    Do not write a second one.
    """
    if scope.is_unrestricted:
        return true()

    if not scope.allowed_tickers:
        return false()

    return Chunk.company_ticker.in_(list(scope.allowed_tickers))
