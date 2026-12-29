"""content registry: modules + module_assets + approved 24-module seed

Additive-only: two new tables and the seed rows every environment must
share. Module titles come from the approved master curriculum spec and
live in one place — app/services/content_registry.MODULE_SEED_ROWS — so
the migration and the test harness can never drift apart. Every row
seeds as status='draft', publishable=false; the MIL06 clinical gate is
enforced in the API layer (app/api/v1/admin_content.py), not in data.

Revision ID: 0007
Revises: 0006
Create Date: 2027-01-02
"""
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op
from app.services.content_registry import MODULE_SEED_ROWS

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "modules",
        sa.Column("module_code", sa.String(16), primary_key=True),
        sa.Column("audience_track", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("module_order", sa.Integer(), nullable=False),
        sa.Column(
            "status", sa.String(32), nullable=False, server_default=sa.text("'draft'")
        ),
        sa.Column(
            "publishable", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("audience_track", "module_order"),
    )
    op.create_table(
        "module_assets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "module_code",
            sa.String(16),
            sa.ForeignKey("modules.module_code"),
            nullable=False,
        ),
        sa.Column("asset_key", sa.String(64), nullable=False),
        sa.Column("asset_type", sa.String(16), nullable=False),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("file_uri", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("duration_sec", sa.Integer(), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("module_code", "asset_key", "language"),
    )

    # Approved registry seed (frozen titles) — same rows in every environment.
    now = datetime.now(UTC)
    modules_table = sa.table(
        "modules",
        sa.column("module_code", sa.String),
        sa.column("audience_track", sa.String),
        sa.column("title", sa.String),
        sa.column("module_order", sa.Integer),
        sa.column("status", sa.String),
        sa.column("publishable", sa.Boolean),
        sa.column("created_at_utc", sa.DateTime(timezone=True)),
        sa.column("updated_at_utc", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        modules_table,
        [
            {
                "module_code": str(row["module_code"]),
                "audience_track": str(row["audience_track"]),
                "title": str(row["title"]),
                "module_order": row["module_order"],
                "status": "draft",
                "publishable": False,
                "created_at_utc": now,
                "updated_at_utc": now,
            }
            for row in MODULE_SEED_ROWS
        ],
    )


def downgrade() -> None:
    op.drop_table("module_assets")
    op.drop_table("modules")
