"""audit_log table + admin_users.is_active

Additive-only: new append-only audit_log table; admin_users gains
is_active (default true) so staff suspension is a first-class state
instead of a far-future lockout hack. Nothing existing is narrowed.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-30
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONVariant = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "audit_log",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "occurred_at_utc",
            sa.DateTime(timezone=True),
            nullable=False,
            index=True,
        ),
        sa.Column("actor_email", sa.String(255), nullable=False),
        sa.Column("actor_role", sa.String(32), nullable=False),
        sa.Column("action", sa.String(64), nullable=False, index=True),
        sa.Column("target", sa.String(255), nullable=True),
        sa.Column("detail", JSONVariant, nullable=True),
    )
    op.add_column(
        "admin_users",
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("admin_users", "is_active")
    op.drop_table("audit_log")
