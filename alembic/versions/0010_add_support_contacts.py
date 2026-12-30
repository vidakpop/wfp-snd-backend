"""support contacts: offline help directory (admin-controlled)

Additive-only: one new table. No seeds — contacts are authored by
programme admins (CHP, clinic, safeguarding, SND office numbers are
operational data, not curriculum). The tablet's help affordance dials
these numbers; the phone is stored in full because these are
institutional service contacts, not participant PII.

Revision ID: 0010
Revises: 0009
Create Date: 2027-01-02
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "support_contacts",
        sa.Column("contact_id", sa.String(16), primary_key=True),
        sa.Column("role", sa.String(120), nullable=False),
        sa.Column("scope_type", sa.String(16), nullable=False),
        sa.Column(
            "community_code",
            sa.String(32),
            sa.ForeignKey("communities.community_code"),
            nullable=True,
        ),
        sa.Column("phone", sa.String(32), nullable=False),
        sa.Column("escalation_phone", sa.String(32), nullable=True),
        sa.Column("languages", sa.String(120), nullable=False, server_default=sa.text("'samburu'")),
        sa.Column("operating_hours", sa.String(120), nullable=False, server_default=sa.text("''")),
        sa.Column("active_from", sa.String(10), nullable=True),
        sa.Column("active_to", sa.String(10), nullable=True),
        sa.Column("display_priority", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_support_contacts_scope", "support_contacts", ["scope_type", "community_code"]
    )


def downgrade() -> None:
    op.drop_index("ix_support_contacts_scope", table_name="support_contacts")
    op.drop_table("support_contacts")
