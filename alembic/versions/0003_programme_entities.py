"""programme entities + admin MFA/lockout + device sync facts

New tables: communities, cohorts, facilitators, facilitator_assignments,
participants, alert_records. AdminUser gains TOTP MFA + login lockout;
TabletDevice gains the admin-registry sync facts (§03/§08/§13/§14).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-29
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002_monotonic_bigint"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- AdminUser: MFA (TOTP) + server-side lockout -----------------------
    op.add_column("admin_users", sa.Column("mfa_secret", sa.String(64), nullable=True))
    op.add_column(
        "admin_users",
        sa.Column("mfa_enabled", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
    )
    op.add_column(
        "admin_users",
        sa.Column("mfa_enrolled_at_utc", sa.DateTime(timezone=True),
                  nullable=True),
    )
    op.add_column(
        "admin_users",
        sa.Column("failed_login_count", sa.Integer(), nullable=False,
                  server_default=sa.text("0")),
    )
    op.add_column(
        "admin_users",
        sa.Column("locked_until_utc", sa.DateTime(timezone=True),
                  nullable=True),
    )

    # --- Communities / cohorts ---------------------------------------------
    op.create_table(
        "communities",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("community_code", sa.String(32), nullable=False, unique=True, index=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("county", sa.String(64), nullable=True),
        sa.Column("subcounty", sa.String(64), nullable=True),
        sa.Column("ward", sa.String(64), nullable=True),
        sa.Column("default_language", sa.String(16), nullable=False,
                  server_default=sa.text("'samburu'")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "cohorts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("group_code", sa.String(32), nullable=False, unique=True, index=True),
        sa.Column("community_id", sa.String(36), sa.ForeignKey("communities.id"), nullable=False),
        sa.Column("audience", sa.String(16), nullable=False),
        sa.Column("cohort_name", sa.String(120), nullable=False),
        sa.Column("start_date", sa.String(16), nullable=True),
        sa.Column("target_module", sa.String(32), nullable=True),
        sa.Column("meeting_schedule", sa.String(120), nullable=True),
        sa.Column("roster_size", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    # --- Devices: registry facts -------------------------------------------
    op.add_column("tablet_devices", sa.Column("asset_tag", sa.String(32), nullable=True))
    op.add_column(
        "tablet_devices",
        sa.Column("community_id", sa.String(36),
                  sa.ForeignKey("communities.id"), nullable=True),
    )
    op.add_column("tablet_devices", sa.Column("custodian_code", sa.String(32), nullable=True))
    op.add_column(
        "tablet_devices",
        sa.Column("roster_version", sa.String(32), nullable=True),
    )
    op.add_column(
        "tablet_devices",
        sa.Column("last_sync_at_utc", sa.DateTime(timezone=True),
                  nullable=True),
    )
    op.add_column(
        "tablet_devices",
        sa.Column("last_queue_rows", sa.Integer(), nullable=True),
    )
    op.add_column("tablet_devices", sa.Column("battery_pct", sa.Integer(), nullable=True))
    op.add_column("tablet_devices", sa.Column("storage_free_gb", sa.Integer(), nullable=True))

    # --- People -------------------------------------------------------------
    op.create_table(
        "facilitators",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("facilitator_code", sa.String(32), nullable=False, unique=True, index=True),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("languages", sa.String(120), nullable=False, server_default=sa.text("'samburu'")),
        sa.Column("status", sa.String(32), nullable=False, server_default=sa.text("'active'")),
        sa.Column("device_id", sa.String(32),
                  sa.ForeignKey("tablet_devices.tablet_device_id"),
                  nullable=True),
        sa.Column("login_provisioning", sa.String(32), nullable=False,
                  server_default=sa.text("'tablet_only'")),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "facilitator_assignments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("facilitator_id", sa.String(36),
                  sa.ForeignKey("facilitators.id"), nullable=False),
        sa.Column("cohort_id", sa.String(36), sa.ForeignKey("cohorts.id"), nullable=False),
        sa.Column("valid_from", sa.String(16), nullable=False),
        sa.Column("valid_to", sa.String(16), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.String(255), nullable=True),
    )
    op.create_table(
        "participants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("participant_code", sa.String(48), nullable=False, unique=True, index=True),
        sa.Column("cohort_id", sa.String(36), sa.ForeignKey("cohorts.id"), nullable=False),
        sa.Column("preferred_language", sa.String(16), nullable=False,
                  server_default=sa.text("'samburu'")),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("ivr_opt_in", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("ivr_consent_at_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("msisdn_hash", sa.String(64), nullable=True),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    # --- Alerts (§13) --------------------------------------------------------
    op.create_table(
        "alert_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("alert_code", sa.String(32), nullable=False, unique=True, index=True),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("alert_type", sa.String(64), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("affected_kind", sa.String(24), nullable=False),
        sa.Column("affected_ref", sa.String(48), nullable=False),
        sa.Column("recommended_action", sa.Text(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'open'")),
        sa.Column("owner", sa.String(64), nullable=True),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("first_occurred_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latest_occurred_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolution_note", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("alert_records")
    op.drop_table("participants")
    op.drop_table("facilitator_assignments")
    op.drop_table("facilitators")
    op.drop_column("tablet_devices", "storage_free_gb")
    op.drop_column("tablet_devices", "battery_pct")
    op.drop_column("tablet_devices", "last_queue_rows")
    op.drop_column("tablet_devices", "last_sync_at_utc")
    op.drop_column("tablet_devices", "roster_version")
    op.drop_column("tablet_devices", "custodian_code")
    op.drop_column("tablet_devices", "community_id")
    op.drop_column("tablet_devices", "asset_tag")
    op.drop_table("cohorts")
    op.drop_table("communities")
    op.drop_column("admin_users", "locked_until_utc")
    op.drop_column("admin_users", "failed_login_count")
    op.drop_column("admin_users", "mfa_enrolled_at_utc")
    op.drop_column("admin_users", "mfa_enabled")
    op.drop_column("admin_users", "mfa_secret")
