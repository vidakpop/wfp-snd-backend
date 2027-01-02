"""device_enrolments: tablets ask to join, an admin approves them

Additive-only migration: creates a new table, touches nothing existing.
Tablets provisioned with a minted token keep working.

Revision ID: 0024
Revises: 0023
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "device_enrolments",
        sa.Column("install_id", sa.String(36), primary_key=True),
        sa.Column("secret_sha256", sa.String(64), nullable=False),
        sa.Column("code", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("hardware_id", sa.String(64), nullable=True, index=True),
        sa.Column("manufacturer", sa.String(64), nullable=True),
        sa.Column("model", sa.String(64), nullable=True),
        sa.Column("os_version", sa.String(32), nullable=True),
        sa.Column("apk_version", sa.String(32), nullable=True),
        sa.Column("claimed_device_id", sa.String(32), nullable=True),
        sa.Column(
            "tablet_device_id",
            sa.String(32),
            sa.ForeignKey("tablet_devices.tablet_device_id"),
            nullable=True,
            index=True,
        ),
        sa.Column("requested_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_contact_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.String(255), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("device_enrolments")
