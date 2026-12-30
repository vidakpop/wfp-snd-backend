"""Content packages carry their published manifest snapshot.

The tablet-facing GET /api/v1/packages/latest serves the manifest that was
frozen at publish time — never recomputed from live module state — so a
published package is an immutable, rollback-able snapshot (A09).

Revision ID: 0012
Revises: 0011
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "content_packages",
        sa.Column("manifest_json", sa.Text(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("content_packages", "manifest_json")
