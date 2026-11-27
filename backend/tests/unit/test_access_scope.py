import inspect
import uuid

import pytest
from sqlalchemy.sql.elements import BinaryExpression

from app.auth.scope import AccessScope
from app.retrieval.queries import search_chunks
from app.retrieval.scope_filter import build_scope_filter


def test_retrieval_signature_strictly_requires_scope() -> None:
    """Non-negotiable rule 1: Retrieval functions take a required AccessScope

    argument with no default. Never retrieve first and filter after.
    """
    sig = inspect.signature(search_chunks)
    assert "scope" in sig.parameters, "search_chunks must declare a 'scope' parameter"

    scope_param = sig.parameters["scope"]
    assert scope_param.default == inspect.Parameter.empty, (
        "scope parameter must have NO default value"
    )

    # Calling search_chunks without scope must raise a TypeError at runtime
    with pytest.raises(TypeError):
        # pyright: ignore[reportCallIssue]
        search_chunks(None, "query")  # type: ignore[call-arg]


def test_access_scope_normalization() -> None:
    """Tickers and roles are normalized to uppercase and stripped."""
    scope = AccessScope(
        user_id=uuid.uuid4(),
        role="  Analyst  ",
        allowed_tickers=frozenset({" aapl ", "nvda", "MsFt"}),
    )
    assert scope.role == "analyst"
    assert scope.allowed_tickers == frozenset({"AAPL", "NVDA", "MSFT"})


def test_access_scope_allows_ticker() -> None:
    """Analyst only accesses permitted tickers; partner accesses all."""
    user_id = uuid.uuid4()
    analyst_scope = AccessScope(
        user_id=user_id,
        role="analyst",
        allowed_tickers=frozenset({"AAPL"}),
    )
    assert analyst_scope.allows_ticker("AAPL") is True
    assert analyst_scope.allows_ticker("aapl") is True
    assert analyst_scope.allows_ticker("MSFT") is False
    assert analyst_scope.allows_ticker("NVDA") is False

    partner_scope = AccessScope(
        user_id=user_id,
        role="partner",
        allowed_tickers=frozenset(),
    )
    assert partner_scope.is_unrestricted is True
    assert partner_scope.allows_ticker("AAPL") is True
    assert partner_scope.allows_ticker("MSFT") is True
    assert partner_scope.allows_ticker("UNKNOWN_TICKER") is True

    empty_scope = AccessScope(
        user_id=user_id,
        role="analyst",
        allowed_tickers=frozenset(),
    )
    assert empty_scope.allows_ticker("AAPL") is False


def test_access_scope_hash_determinism() -> None:
    """Identical coverage yields identical hash; order does not matter."""
    u1, u2 = uuid.uuid4(), uuid.uuid4()
    scope1 = AccessScope(user_id=u1, role="analyst", allowed_tickers=frozenset({"AAPL", "MSFT"}))
    scope2 = AccessScope(user_id=u2, role="analyst", allowed_tickers=frozenset({"MSFT", "AAPL"}))
    assert scope1.coverage_hash() == scope2.coverage_hash()

    scope_diff = AccessScope(user_id=u1, role="analyst", allowed_tickers=frozenset({"AAPL", "NVDA"}))
    assert scope1.coverage_hash() != scope_diff.coverage_hash()

    partner_scope = AccessScope(user_id=u1, role="partner", allowed_tickers=frozenset())
    assert partner_scope.coverage_hash() != scope1.coverage_hash()


def test_build_scope_filter_expression() -> None:
    """build_scope_filter returns appropriate SQL expressions."""
    user_id = uuid.uuid4()
    partner_scope = AccessScope(user_id=user_id, role="partner", allowed_tickers=frozenset())
    assert str(build_scope_filter(partner_scope)) == "true"

    empty_scope = AccessScope(user_id=user_id, role="analyst", allowed_tickers=frozenset())
    assert str(build_scope_filter(empty_scope)) == "false"

    analyst_scope = AccessScope(user_id=user_id, role="analyst", allowed_tickers=frozenset({"AAPL"}))
    expr = build_scope_filter(analyst_scope)
    assert isinstance(expr, BinaryExpression)
    assert "chunks.company_ticker IN" in str(expr)
