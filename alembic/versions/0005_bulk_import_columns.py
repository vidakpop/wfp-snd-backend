"""facilitators.staff_reference + participants.internal_reference

Additive-only: bulk import contracts reference these code columns
(no PII — codes only). Nothing existing is touched.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-29
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "facilitators",
        sa.Column("staff_reference", sa.String(64), nullable=True),
    )
    op.add_column(
        "participants",
        sa.Column("internal_reference", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("participants", "internal_reference")
    op.drop_column("facilitators", "staff_reference")
