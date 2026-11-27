"""Add parser_commit to filings table

Revision ID: 003_add_parser_commit
Revises: 002_enable_rls
Create Date: 2026-11-23 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "003_add_parser_commit"
down_revision: str | None = "002_enable_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("filings", sa.Column("parser_commit", sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column("filings", "parser_commit")
