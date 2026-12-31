"""Typed delivery projections — session_records + attendance_records.

The models docstring has promised these Phase 1B normalised views since
the start: synced_entities keeps every tablet row verbatim (idempotent
landing zone), and these two tables are what the admin console actually
reads (group page sessions, participant attendance history, facilitator
session records, analytics). Keyed by the wire entity_uuid; single-writer
latest-snapshot-wins upserts — same semantics as synced_entities.

Revision ID: 0015
Revises: 0014
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_records",
        sa.Column("session_uuid", sa.String(64), primary_key=True),
        sa.Column("tablet_device_id", sa.String(32), nullable=True),
        sa.Column("device_profile", sa.String(32), nullable=True),
        sa.Column("delivery_mode", sa.String(32), nullable=True),
        sa.Column("audience_track", sa.String(16), nullable=True),
        sa.Column("module_id", sa.String(64), nullable=True),
        sa.Column("content_version", sa.String(64), nullable=True),
        sa.Column("facilitator_code", sa.String(32), nullable=True),
        sa.Column("group_cohort_id", sa.String(32), nullable=True),
        sa.Column("participant_user_id", sa.Integer, nullable=True),
        sa.Column("attendees_registered_count", sa.Integer, nullable=True),
        sa.Column("attendees_guest_count", sa.Integer, nullable=True),
        sa.Column("session_date_local", sa.String(16), nullable=True),
        sa.Column("started_at_local", sa.String(40), nullable=True),
        sa.Column("ended_at_local", sa.String(40), nullable=True),
        sa.Column("active_duration_sec", sa.Integer, nullable=True),
        sa.Column("paused_duration_sec", sa.Integer, nullable=True),
        sa.Column("start_monotonic_ms", sa.BigInteger(), nullable=True),
        sa.Column("boot_sequence_id", sa.Integer, nullable=True),
        sa.Column("completion_status", sa.String(16), nullable=True),
        sa.Column("recap_video_completed", sa.Boolean, nullable=True),
        sa.Column("support_requested", sa.Boolean, nullable=True),
        sa.Column("quiz_score_pct", sa.Float, nullable=True),
        sa.Column("clock_trust_status", sa.String(32), nullable=True),
        sa.Column(
            "server_verified_utc", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "projected_at_utc",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_session_records_tablet_device_id",
        "session_records",
        ["tablet_device_id"],
    )
    op.create_index(
        "ix_session_records_audience_track", "session_records", ["audience_track"]
    )
    op.create_index(
        "ix_session_records_facilitator_code",
        "session_records",
        ["facilitator_code"],
    )
    op.create_index(
        "ix_session_records_group_cohort_id", "session_records", ["group_cohort_id"]
    )
    op.create_index(
        "ix_session_records_completion_status",
        "session_records",
        ["completion_status"],
    )

    op.create_table(
        "attendance_records",
        sa.Column("attendance_uuid", sa.String(64), primary_key=True),
        sa.Column("session_uuid", sa.String(64), nullable=False),
        sa.Column("tablet_device_id", sa.String(32), nullable=True),
        sa.Column("group_cohort_id", sa.String(32), nullable=True),
        sa.Column("participant_code", sa.String(48), nullable=True),
        sa.Column("display_label", sa.String(120), nullable=True),
        sa.Column("present", sa.Boolean, nullable=True),
        sa.Column("pin_display", sa.String(12), nullable=True),
        sa.Column("ivr_linked", sa.Boolean, nullable=True),
        sa.Column("ivr_mobile_masked", sa.String(32), nullable=True),
        sa.Column("ivr_link_consent", sa.Boolean, nullable=True),
        sa.Column("recorded_at_local", sa.String(40), nullable=True),
        sa.Column("monotonic_ms", sa.BigInteger(), nullable=True),
        sa.Column("boot_sequence_id", sa.Integer, nullable=True),
        sa.Column("clock_trust_status", sa.String(32), nullable=True),
        sa.Column(
            "server_verified_utc", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "projected_at_utc",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_attendance_records_session_uuid",
        "attendance_records",
        ["session_uuid"],
    )
    op.create_index(
        "ix_attendance_records_tablet_device_id",
        "attendance_records",
        ["tablet_device_id"],
    )
    op.create_index(
        "ix_attendance_records_group_cohort_id",
        "attendance_records",
        ["group_cohort_id"],
    )
    op.create_index(
        "ix_attendance_records_participant_code",
        "attendance_records",
        ["participant_code"],
    )


def downgrade() -> None:
    op.drop_table("attendance_records")
    op.drop_table("session_records")
