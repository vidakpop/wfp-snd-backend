"""initial schema: admin_users, tablet_devices, content_packages,
synced_entities, sync_batches

Revision ID: 0001
Revises:
Create Date: 2026-12-28
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONVariant = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "admin_users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True, index=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "tablet_devices",
        sa.Column("tablet_device_id", sa.String(32), primary_key=True),
        sa.Column("device_profile", sa.String(16), nullable=False),
        sa.Column("group_cohort_id", sa.String(32), nullable=True),
        sa.Column("apk_version", sa.String(32), nullable=True),
        sa.Column("active_package_version", sa.String(64), nullable=True),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provisioned_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at_utc", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "content_packages",
        sa.Column("package_version", sa.String(64), primary_key=True),
        sa.Column("audience_track", sa.String(16), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("bundle_url", sa.Text(), nullable=True),
        sa.Column(
            "approval_status", sa.String(32), nullable=False,
            server_default="draft_placeholder",
        ),
        sa.Column("publishable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "synced_entities",
        sa.Column("entity_uuid", sa.String(36), primary_key=True),
        sa.Column("entity_table", sa.String(64), nullable=False, index=True),
        sa.Column("tablet_device_id", sa.String(32), nullable=False, index=True),
        sa.Column("payload", JSONVariant, nullable=False),
        sa.Column("server_verified_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("clock_trust_status", sa.String(32), nullable=False, server_default="TRUSTED"),
        sa.Column("received_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "sync_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sync_batch_uuid", sa.String(36), nullable=False, index=True),
        sa.Column(
            "tablet_device_id",
            sa.String(32),
            sa.ForeignKey("tablet_devices.tablet_device_id"),
            nullable=False,
        ),
        sa.Column("transport_method", sa.String(16), nullable=False),
        sa.Column("initiated_at_local", sa.String(64), nullable=False),
        sa.Column("monotonic_ms", sa.Integer(), nullable=False),
        sa.Column("boot_sequence_id", sa.Integer(), nullable=False),
        sa.Column("app_version", sa.String(32), nullable=False),
        sa.Column("contract_version", sa.String(16), nullable=False),
        sa.Column("content_version", sa.String(64), nullable=False),
        sa.Column("server_received_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("clock_skew_offset_sec", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_sent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_accepted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_deduped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows_rejected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("payload_sha256", sa.String(64), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=False, server_default="200"),
        sa.UniqueConstraint("sync_batch_uuid", "tablet_device_id"),
    )


def downgrade() -> None:
    op.drop_table("sync_batches")
    op.drop_table("synced_entities")
    op.drop_table("content_packages")
    op.drop_table("tablet_devices")
    op.drop_table("admin_users")
