import sys
from pathlib import Path

from sqlalchemy import Column, MetaData, String, Table

# Add migrations directory to sys.path to import env.py
migrations_dir = Path(__file__).resolve().parents[2] / "migrations"
if str(migrations_dir) not in sys.path:
    sys.path.insert(0, str(migrations_dir))

from env import include_object  # type: ignore[import-not-found]


def test_include_object_excludes_auth_schema() -> None:
    """Verify that any table or column in the 'auth' schema is excluded from autogenerate."""
    meta = MetaData()

    # Table in 'auth' schema (like Supabase Auth's auth.users)
    auth_users_table = Table("users", meta, Column("id", String), schema="auth")
    auth_user_id_col = auth_users_table.c.id

    assert include_object(auth_users_table, "users", "table", False, None) is False
    assert include_object(auth_user_id_col, "id", "column", False, None) is False


def test_include_object_includes_public_tables() -> None:
    """Verify that public application tables and columns are included in autogenerate."""
    meta = MetaData()

    # Table in 'public' schema
    chunks_table = Table("chunks", meta, Column("id", String))
    chunk_id_col = chunks_table.c.id

    assert include_object(chunks_table, "chunks", "table", False, None) is True
    assert include_object(chunk_id_col, "id", "column", False, None) is True


def test_include_object_excludes_chunks_partitions() -> None:
    """Verify that child partition tables of chunks are excluded from autogenerate."""
    meta = MetaData()

    partition_table = Table("chunks_technology", meta, Column("id", String))
    partition_col = partition_table.c.id

    assert include_object(partition_table, "chunks_technology", "table", False, None) is False
    assert include_object(partition_col, "id", "column", False, None) is False
