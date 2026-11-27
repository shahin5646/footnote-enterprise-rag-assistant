"""Hermetic $0.00 tests for M5 Step 2 schema, Alembic migration 006, compose Redis, and Render cron/worker."""

from __future__ import annotations

from pathlib import Path

import yaml
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.config import settings
from app.db.models import AnswerCache, Base, Filing, IngestionJob

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


def test_m5_orm_models_and_indexes() -> None:
    assert "superseded_by_accession" in Filing.__table__.c
    assert "withdrawn_at" in Filing.__table__.c

    job_tbl = IngestionJob.__table__
    assert job_tbl.name == "ingestion_jobs"
    job_idx_names = {idx.name for idx in job_tbl.indexes}
    assert "ix_ingestion_jobs_status_run_after" in job_idx_names
    idx = next(i for i in job_tbl.indexes if i.name == "ix_ingestion_jobs_status_run_after")
    assert [c.name for c in idx.columns] == ["status", "run_after"]

    cache_tbl = AnswerCache.__table__
    assert cache_tbl.name == "answer_cache"
    cache_idx_names = {idx.name for idx in cache_tbl.indexes}
    assert "ix_answer_cache_valid_coverage" in cache_idx_names
    assert "ix_answer_cache_embedding_hnsw" in cache_idx_names
    assert "ingestion_jobs" in Base.metadata.tables
    assert "answer_cache" in Base.metadata.tables
    assert settings.REDIS_URL.startswith("redis://")


def test_alembic_006_linear_chain_and_ddl() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    revisions = {rev.revision for rev in script.walk_revisions()}
    assert "006_m5_ingestion_jobs_and_cache" in revisions

    mig_path = BACKEND_DIR / "migrations" / "versions" / "006_m5_ingestion_jobs_and_cache.py"
    text = mig_path.read_text(encoding="utf-8")
    assert "ix_ingestion_jobs_status_run_after" in text
    assert "ix_answer_cache_embedding_hnsw" in text
    assert "superseded_by_accession" in text


def test_alembic_007_read_login_role_head() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    revisions = {rev.revision for rev in script.walk_revisions()}
    assert "007_read_login_role" in revisions

    mig_path = BACKEND_DIR / "migrations" / "versions" / "007_read_login_role.py"
    text = mig_path.read_text(encoding="utf-8")
    assert "footnote_reader" in text
    assert "IN ROLE footnote_api" in text
    assert "default_transaction_read_only = on" in text
    assert "PASSWORD" not in text


def test_alembic_008_semantic_cache_forms_ttl_head() -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["008_semantic_cache_forms_ttl"]

    mig_path = BACKEND_DIR / "migrations" / "versions" / "008_semantic_cache_forms_ttl.py"
    text = mig_path.read_text(encoding="utf-8")
    assert "resolved_filing_types" in text
    assert "ix_answer_cache_scope_lookup" in text
    assert "answer_cache_api_select" in text


def test_docker_compose_redis_and_render_worker_cron() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "redis" in compose["services"]
    assert compose["services"]["redis"]["image"].startswith("redis:")

    blueprint = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
    services = {s["name"]: s for s in blueprint["services"]}
    assert services["footnote-worker"]["type"] == "worker"
    assert "app.ingestion.worker" in services["footnote-worker"]["dockerCommand"]
    assert services["footnote-discovery"]["type"] == "cron"
    assert services["footnote-discovery"]["schedule"] == "*/30 * * * *"
    assert "app.ingestion.discovery" in services["footnote-discovery"]["dockerCommand"]
