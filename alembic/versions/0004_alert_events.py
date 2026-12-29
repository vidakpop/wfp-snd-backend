"""alert_events: audit trail for alert acknowledge/resolve actions

Additive-only migration (§2.2 contract): creates a new table, touches
nothing existing. Old APKs and the sync path are unaffected.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-29
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alert_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "alert_id",
            sa.String(36),
            sa.ForeignKey("alert_records.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("actor_email", sa.String(255), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("alert_events")
