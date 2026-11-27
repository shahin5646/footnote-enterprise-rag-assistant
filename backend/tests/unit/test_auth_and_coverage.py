"""Unit tests for M3 Step 10: invite-only auth, coverage loading, and Part B B2 read-only API role."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from app.auth.service import (
    AuthVerificationError,
    get_current_scope,
    is_email_domain_allowed,
    load_access_scope,
    verify_supabase_jwt,
)
from app.core.config import settings
from app.db.engine import assert_read_only_sql, read_engine

REPO_ROOT = Path(__file__).resolve().parents[3]


def _sign_hs256_jwt(payload: dict[str, Any], secret: str, *, alg: str = "HS256") -> str:
    def _enc(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    header_b64 = _enc({"alg": alg, "typ": "JWT"})
    payload_b64 = _enc(payload)
    sig = hmac.new(
        secret.encode("utf-8"), f"{header_b64}.{payload_b64}".encode("ascii"), hashlib.sha256
    ).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{header_b64}.{payload_b64}.{sig_b64}"


@dataclass
class _ScalarResult:
    value: Any = None
    items: list[Any] | None = None

    def scalar_one_or_none(self) -> Any:
        return self.value

    def scalars(self) -> _ScalarResult:
        return self

    def all(self) -> list[Any]:
        return self.items or []


class _FakeCoverageSession:
    def __init__(self, profiles: dict[uuid.UUID, str], coverages: dict[uuid.UUID, list[str]]) -> None:
        self.profiles = profiles
        self.coverages = coverages
        self.calls = 0

    async def execute(self, stmt: Any) -> _ScalarResult:
        self.calls += 1
        sql_str = str(stmt)
        params = stmt.compile().params
        user_id = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
        assert user_id is not None

        if "FROM profiles" in sql_str:
            role = self.profiles.get(user_id)
            if role is None:
                return _ScalarResult(value=None)
            return _ScalarResult(value=type("_ProfileRow", (), {"id": user_id, "role": role})())

        if "FROM analyst_coverage" in sql_str:
            return _ScalarResult(items=list(self.coverages.get(user_id, [])))

        raise AssertionError(f"Unexpected SQL statement in auth loader: {sql_str}")


def test_invite_only_email_domain_and_jwt_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    """Invite-only JWT verification must check HS256 signature, expiry, confirmed email, and firm domain."""
    secret = "test-super-secret-jwt-key-32-chars"
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", secret)
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", "driftwood.example,research.driftwood.example")

    uid = uuid.uuid4()
    now = 1_800_000_000.0
    valid_token = _sign_hs256_jwt(
        {
            "sub": str(uid),
            "email": "analyst@driftwood.example",
            "email_confirmed_at": "2026-11-01T00:00:00Z",
            "exp": now + 3600,
        },
        secret,
    )
    claims = verify_supabase_jwt(valid_token, now_epoch=now)
    assert claims.user_id == uid
    assert claims.email == "analyst@driftwood.example"
    assert is_email_domain_allowed("analyst@research.driftwood.example") is True
    assert is_email_domain_allowed("outsider@gmail.com") is False

    # Rejected: external domain even with valid signature
    bad_domain_tok = _sign_hs256_jwt(
        {"sub": str(uid), "email": "outsider@gmail.com", "exp": now + 3600}, secret
    )
    with pytest.raises(AuthVerificationError) as exc_dom:
        verify_supabase_jwt(bad_domain_tok, now_epoch=now)
    assert exc_dom.value.status_code == 403

    # Rejected: unconfirmed account
    unconfirmed_tok = _sign_hs256_jwt(
        {"sub": str(uid), "email": "analyst@driftwood.example", "email_confirmed_at": None, "exp": now + 3600},
        secret,
    )
    with pytest.raises(AuthVerificationError) as exc_unconf:
        verify_supabase_jwt(unconfirmed_tok, now_epoch=now)
    assert exc_unconf.value.status_code == 403

    # Rejected: expired token & unsigned alg=none & bad signature
    expired_tok = _sign_hs256_jwt(
        {"sub": str(uid), "email": "analyst@driftwood.example", "exp": now - 5}, secret
    )
    with pytest.raises(AuthVerificationError) as exc_exp:
        verify_supabase_jwt(expired_tok, now_epoch=now)
    assert exc_exp.value.status_code == 401

    none_alg_tok = _sign_hs256_jwt(
        {"sub": str(uid), "email": "analyst@driftwood.example", "exp": now + 3600}, secret, alg="none"
    )
    with pytest.raises(AuthVerificationError):
        verify_supabase_jwt(none_alg_tok, now_epoch=now)

    tampered_tok = valid_token[:-4] + "AAAA"
    with pytest.raises(AuthVerificationError):
        verify_supabase_jwt(tampered_tok, now_epoch=now)


@pytest.mark.asyncio
async def test_invite_only_profile_and_immediate_coverage_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uninvited users (no Profile row) fail closed; analyst coverage changes apply on next request."""
    secret = "test-super-secret-jwt-key-32-chars"
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", secret)
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", "driftwood.example")

    uninvited_id = uuid.uuid4()
    analyst_id = uuid.uuid4()
    partner_id = uuid.uuid4()

    session = _FakeCoverageSession(
        profiles={analyst_id: "analyst", partner_id: "partner"},
        coverages={analyst_id: ["nvda", "aapl"]},
    )

    # Uninvited user (even with valid firm token) must be denied because no Profile row exists
    uninvited_tok = _sign_hs256_jwt(
        {"sub": str(uninvited_id), "email": "new@driftwood.example", "exp": time.time() + 600},
        secret,
    )
    with pytest.raises(HTTPException) as exc_uninv:
        await get_current_scope(authorization=f"Bearer {uninvited_tok}", session=session)  # type: ignore[arg-type]
    assert exc_uninv.value.status_code == 403

    # Invited analyst loads normalized tickers
    analyst_tok = _sign_hs256_jwt(
        {"sub": str(analyst_id), "email": "analyst@driftwood.example", "exp": time.time() + 600},
        secret,
    )
    scope_1 = await get_current_scope(authorization=f"Bearer {analyst_tok}", session=session)  # type: ignore[arg-type]
    assert scope_1.role == "analyst"
    assert scope_1.allowed_tickers == frozenset({"NVDA", "AAPL"})

    # Immediate ACL update in DB takes effect on very next request (architecture §8a)
    session.coverages[analyst_id] = ["NVDA"]
    scope_2 = await get_current_scope(authorization=f"Bearer {analyst_tok}", session=session)  # type: ignore[arg-type]
    assert scope_2.allowed_tickers == frozenset({"NVDA"})
    assert scope_1.coverage_hash() != scope_2.coverage_hash()

    # Partner loads unrestricted scope
    partner_scope = await load_access_scope(session, user_id=partner_id)  # type: ignore[arg-type]
    assert partner_scope.is_unrestricted is True


def test_api_role_cannot_write_index_tables() -> None:
    """Part B B2: read_engine / API role rejects writes to filings/chunks and migration grants SELECT only."""
    # 1. Runtime read_engine before_cursor_execute hook and assert_read_only_sql guard block all write DML/DDL
    blocked_statements = [
        "INSERT INTO filings (company_ticker, form) VALUES ('AAPL', '10-K')",
        "  update chunks set text = 'tampered' where id = 'c1'",
        "DELETE FROM chunks WHERE company_ticker = 'AAPL'",
        "TRUNCATE TABLE filings CASCADE",
        "DROP TABLE chunks",
    ]
    for sql in blocked_statements:
        with pytest.raises(PermissionError):
            assert_read_only_sql(sql)

    # Read queries succeed through assert_read_only_sql
    assert_read_only_sql("SELECT id, company_ticker FROM chunks WHERE company_ticker = 'NVDA'")
    assert read_engine is not None

    # 2. Verify Alembic migration 004 defines least-privilege footnote_api role with SELECT only on index tables
    mig_path = REPO_ROOT / "backend" / "migrations" / "versions" / "004_api_read_role.py"
    mig_src = mig_path.read_text(encoding="utf-8")
    assert "CREATE ROLE footnote_api" in mig_src
    assert "GRANT SELECT ON TABLE" in mig_src
    assert "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE" in mig_src
    for tbl in ("filings", "chunks", "companies", "profiles", "analyst_coverage"):
        assert tbl in mig_src


def test_unrestricted_scope_not_default_anywhere() -> None:
    """No retrieval or graph entry point may omit required scope or build unrestricted AccessScope by default."""
    import inspect

    from app.auth.scope import AccessScope
    from app.cache.answer_cache import AnswerCacheService, build_evidence_cache_key
    from app.graph.graph import run_chat_graph
    from app.graph.nodes.analyze import analyze_question, run_pre_retrieval_gate
    from app.graph.nodes.merge import merge_subquery_evidence
    from app.graph.nodes.retrieve import retrieve_for_subquery
    from app.retrieval.context import assemble_context
    from app.retrieval.queries import (
        chunks_by_ids_scoped,
        full_text_search_chunks,
        hybrid_search_chunks,
        search_chunks,
        vector_search_chunks,
    )
    from app.retrieval.rerank import (
        enforce_access_scope_on_chunks,
        expand_table_parts,
        rerank_chunks,
        rerank_chunks_with_fallback,
    )

    scoped_fns = (
        search_chunks,
        vector_search_chunks,
        full_text_search_chunks,
        hybrid_search_chunks,
        chunks_by_ids_scoped,
        expand_table_parts,
        rerank_chunks,
        rerank_chunks_with_fallback,
        enforce_access_scope_on_chunks,
        assemble_context,
        analyze_question,
        run_pre_retrieval_gate,
        retrieve_for_subquery,
        merge_subquery_evidence,
        run_chat_graph,
        build_evidence_cache_key,
        AnswerCacheService.lookup_evidence,
        AnswerCacheService.store_evidence,
    )
    for fn in scoped_fns:
        sig = inspect.signature(fn)
        assert "scope" in sig.parameters, f"{fn.__name__} missing scope parameter"
        assert sig.parameters["scope"].default is inspect.Parameter.empty, (
            f"{fn.__name__}.scope must have NO default"
        )

    # AccessScope cannot be constructed without explicit user_id, role, allowed_tickers
    with pytest.raises(TypeError):
        AccessScope()  # type: ignore[call-arg]

    # Verify src/app/retrieval, src/app/graph, src/app/api never instantiate AccessScope directly
    import ast

    for folder in ("retrieval", "graph", "api"):
        for py_file in (REPO_ROOT / "backend" / "src" / "app" / folder).rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn_node = node.func
                    called = (
                        fn_node.id
                        if isinstance(fn_node, ast.Name)
                        else fn_node.attr
                        if isinstance(fn_node, ast.Attribute)
                        else ""
                    )
                    assert called != "AccessScope", f"Direct AccessScope instantiation in {py_file}"
                    assert called != "from_db_profile", f"Direct from_db_profile call in {py_file}"


@pytest.mark.asyncio
async def test_acl_change_within_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Access coverage changes take immediate effect on the very next authenticated request."""
    secret = "test-super-secret-jwt-key-32-chars"
    monkeypatch.setattr(settings, "SUPABASE_JWT_SECRET", secret)
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", "driftwood.example")

    uid = uuid.uuid4()
    session = _FakeCoverageSession(profiles={uid: "analyst"}, coverages={uid: ["AAPL"]})
    token = _sign_hs256_jwt(
        {"sub": str(uid), "email": "analyst@driftwood.example", "exp": time.time() + 600},
        secret,
    )

    scope_before = await get_current_scope(authorization=f"Bearer {token}", session=session)  # type: ignore[arg-type]
    assert scope_before.allows_ticker("AAPL") is True
    assert scope_before.allows_ticker("MSFT") is False

    # Admin updates analyst_coverage row in DB; next request enforces new ACL immediately (0s delay)
    session.coverages[uid] = ["MSFT"]
    scope_after = await get_current_scope(authorization=f"Bearer {token}", session=session)  # type: ignore[arg-type]
    assert scope_after.allows_ticker("AAPL") is False
    assert scope_after.allows_ticker("MSFT") is True


@pytest.mark.asyncio
async def test_es256_jwks_verification_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Supabase ES256 tokens verify via JWKS, handle key rotation, and fail closed on invalid keys."""
    import httpx
    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec

    from app.auth.service import reset_jwks_cache

    reset_jwks_cache()
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(settings, "ALLOWED_EMAIL_DOMAINS", "email.com")

    def _make_ec_jwk(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
        priv = ec.generate_private_key(ec.SECP256R1())
        pub_numbers = priv.public_key().public_numbers()

        def _b64_coord(val: int) -> str:
            return base64.urlsafe_b64encode(val.to_bytes(32, "big")).decode("ascii").rstrip("=")

        jwk_dict = {
            "kid": kid,
            "kty": "EC",
            "crv": "P-256",
            "alg": "ES256",
            "use": "sig",
            "x": _b64_coord(pub_numbers.x),
            "y": _b64_coord(pub_numbers.y),
        }
        return priv, jwk_dict

    priv_1, jwk_1 = _make_ec_jwk("kid-1")
    priv_2, jwk_2 = _make_ec_jwk("kid-2")
    now = 1_800_000_000.0
    uid = uuid.uuid4()

    tok_1 = jwt.encode(
        {
            "sub": str(uid),
            "email": "analyst1@email.com",
            "aud": "authenticated",
            "exp": now + 3600,
        },
        priv_1,
        algorithm="ES256",
        headers={"kid": "kid-1"},
    )
    claims = verify_supabase_jwt(tok_1, jwks_keys={"kid-1": jwk_1}, now_epoch=now)
    assert claims.user_id == uid
    assert claims.email == "analyst1@email.com"

    # Unknown kid, wrong key, and HS256-alg confusion must fail closed with 401
    with pytest.raises(AuthVerificationError) as exc_kid:
        verify_supabase_jwt(tok_1, jwks_keys={"kid-other": jwk_2}, now_epoch=now)
    assert exc_kid.value.status_code == 401

    with pytest.raises(AuthVerificationError) as exc_sig:
        verify_supabase_jwt(tok_1, jwks_keys={"kid-1": {**jwk_2, "kid": "kid-1"}}, now_epoch=now)
    assert exc_sig.value.status_code == 401

    # Disallowed email domain fails with 403 even with valid ES256 signature
    bad_dom_tok = jwt.encode(
        {"sub": str(uid), "email": "intruder@outside.example", "exp": now + 3600},
        priv_1,
        algorithm="ES256",
        headers={"kid": "kid-1"},
    )
    with pytest.raises(AuthVerificationError) as exc_dom:
        verify_supabase_jwt(bad_dom_tok, jwks_keys={"kid-1": jwk_1}, now_epoch=now)
    assert exc_dom.value.status_code == 403

    # End-to-end get_current_scope fetches JWKS asynchronously and refreshes on rotated kid
    jwks_fetches = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal jwks_fetches
        assert str(request.url) == "https://example.supabase.co/auth/v1/.well-known/jwks.json"
        jwks_fetches += 1
        keys = [jwk_1] if jwks_fetches == 1 else [jwk_1, jwk_2]
        return httpx.Response(200, json={"keys": keys})

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.auth.service.httpx.AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    session = _FakeCoverageSession(profiles={uid: "partner"}, coverages={})
    live_tok_1 = jwt.encode(
        {"sub": str(uid), "email": "analyst1@email.com", "exp": time.time() + 600},
        priv_1,
        algorithm="ES256",
        headers={"kid": "kid-1"},
    )
    scope_1 = await get_current_scope(authorization=f"Bearer {live_tok_1}", session=session)  # type: ignore[arg-type]
    assert scope_1.is_unrestricted is True
    assert jwks_fetches == 1

    # New kid-2 triggers single force_refresh against JWKS
    live_tok_2 = jwt.encode(
        {"sub": str(uid), "email": "analyst1@email.com", "exp": time.time() + 600},
        priv_2,
        algorithm="ES256",
        headers={"kid": "kid-2"},
    )
    scope_2 = await get_current_scope(authorization=f"Bearer {live_tok_2}", session=session)  # type: ignore[arg-type]
    assert scope_2.is_unrestricted is True
    assert jwks_fetches == 2
