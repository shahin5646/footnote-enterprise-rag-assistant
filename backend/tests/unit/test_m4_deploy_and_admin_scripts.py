"""Hermetic $0.00 tests for M4 Step 5 Render blueprint, Dockerfile, and admin CLI scripts."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import yaml

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
SCRIPTS_DIR = BACKEND_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from invite_user import (
    invite_supabase_user,
    provision_invited_profile,
    validate_email_domain,
)
from set_coverage import set_user_coverage

from app.db.models import AnalystCoverage, AuditLog, Profile


def test_render_blueprint_and_dockerfile_structure() -> None:
    render_path = REPO_ROOT / "render.yaml"
    dockerfile_path = BACKEND_DIR / "Dockerfile"
    assert render_path.is_file()
    assert dockerfile_path.is_file()

    blueprint = yaml.safe_load(render_path.read_text(encoding="utf-8"))
    services = {s["name"]: s for s in blueprint["services"]}

    assert {"footnote-api", "footnote-redis", "footnote-web"}.issubset(services.keys())

    api = services["footnote-api"]
    assert api["type"] == "web"
    assert api["runtime"] == "docker"
    assert api["rootDir"] == "backend"
    assert api["healthCheckPath"] == "/health"
    assert api["preDeployCommand"] == "uv run alembic upgrade head"
    assert api["plan"] != "free"

    # Secrets remain sync: false or service-wired, never literal keys
    env_map = {item["key"]: item for item in api["envVars"]}
    assert env_map["REDIS_URL"]["fromService"]["name"] == "footnote-redis"
    assert env_map["DATABASE_URL"]["sync"] is False
    assert env_map["SUPABASE_SERVICE_ROLE_KEY"]["sync"] is False
    assert env_map["OPENAI_API_KEY"]["sync"] is False

    web = services["footnote-web"]
    assert web["runtime"] == "static"
    assert web["staticPublishPath"] == "dist"
    assert any(r["type"] == "rewrite" and r["destination"] == "/index.html" for r in web["routes"])
    web_env_keys = {item["key"] for item in web["envVars"]}
    assert "VITE_API_BASE_URL" in web_env_keys
    assert "VITE_API_URL" not in web_env_keys

    env_example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    assert "EDGAR_USER_AGENT=" in env_example
    assert "SEC_USER_AGENT=" not in env_example

    df_text = dockerfile_path.read_text(encoding="utf-8")
    assert "uv sync --frozen --no-dev" in df_text
    assert "USER footnote" in df_text
    assert "uvicorn app.main:app" in df_text
    assert "COPY migrations ./migrations" in df_text


def test_invite_user_domain_allowlist() -> None:
    assert validate_email_domain("Alice@DriftwoodCap.com", "driftwoodcap.com") == "alice@driftwoodcap.com"
    with pytest.raises(ValueError, match="outside ALLOWED_EMAIL_DOMAINS"):
        validate_email_domain("intruder@gmail.com", "driftwoodcap.com")
    with pytest.raises(ValueError, match="ALLOWED_EMAIL_DOMAINS is empty"):
        validate_email_domain("alice@driftwoodcap.com", "")


@pytest.mark.asyncio
async def test_invite_user_supabase_and_db_audit() -> None:
    target_uid = uuid.uuid4()
    actor_uid = uuid.uuid4()
    seen_headers: dict[str, str] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        body = json.loads(request.content.decode("utf-8"))
        assert body == {"email": "analyst@driftwoodcap.com"}
        return httpx.Response(status_code=200, json={"id": str(target_uid)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        got_id = await invite_supabase_user(
            "analyst@driftwoodcap.com",
            supabase_url="https://example.supabase.co",
            service_role_key="sb-service-role-secret",
            http_client=client,
        )
    assert got_id == target_uid
    assert seen_headers["authorization"] == "Bearer sb-service-role-secret"

    added: list[object] = []
    fake_session = MagicMock()
    fake_session.get = AsyncMock(return_value=None)
    exec_res = MagicMock()
    exec_res.scalars.return_value.all.return_value = ["AAPL", "MSFT"]
    fake_session.execute = AsyncMock(return_value=exec_res)
    fake_session.add = MagicMock(side_effect=lambda obj: added.append(obj))
    fake_session.flush = AsyncMock()

    assigned = await provision_invited_profile(
        fake_session,
        user_id=target_uid,
        role="analyst",
        tickers=["AAPL", "MSFT"],
        actor_id=actor_uid,
    )
    assert assigned == ["AAPL", "MSFT"]
    assert any(isinstance(o, Profile) and o.role == "analyst" for o in added)
    assert sum(1 for o in added if isinstance(o, AnalystCoverage)) == 2
    audits = [o for o in added if isinstance(o, AuditLog)]
    assert len(audits) == 1
    assert audits[0].action == "user_invited"
    assert audits[0].metadata_["tickers"] == ["AAPL", "MSFT"]


@pytest.mark.asyncio
async def test_set_coverage_updates_and_rejects_unknown_ticker() -> None:
    target_uid = uuid.uuid4()
    profile_stub = SimpleNamespace(id=target_uid, role="analyst")

    added: list[object] = []
    fake_session = MagicMock()
    fake_session.get = AsyncMock(return_value=profile_stub)

    prev_res = MagicMock()
    prev_res.scalars.return_value.all.return_value = ["AAPL"]
    comp_res = MagicMock()
    comp_res.scalars.return_value.all.return_value = ["NVDA"]
    del_res = MagicMock()
    fake_session.execute = AsyncMock(side_effect=[prev_res, comp_res, del_res])
    fake_session.add = MagicMock(side_effect=lambda obj: added.append(obj))
    fake_session.flush = AsyncMock()

    updated = await set_user_coverage(
        fake_session,
        user_id=target_uid,
        tickers=["NVDA"],
        role="analyst",
    )
    assert updated == ["NVDA"]
    audits = [o for o in added if isinstance(o, AuditLog)]
    assert len(audits) == 1
    assert audits[0].action == "coverage_updated"
    assert audits[0].metadata_ == {
        "role": "analyst",
        "previous_tickers": ["AAPL"],
        "new_tickers": ["NVDA"],
    }

    # Unknown ticker raises before mutation
    prev_res2 = MagicMock()
    prev_res2.scalars.return_value.all.return_value = []
    comp_res2 = MagicMock()
    comp_res2.scalars.return_value.all.return_value = []
    fake_session.execute = AsyncMock(side_effect=[prev_res2, comp_res2])
    with pytest.raises(ValueError, match="Unknown company ticker"):
        await set_user_coverage(fake_session, user_id=target_uid, tickers=["FAKE"])
