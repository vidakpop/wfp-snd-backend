"""Restricted master-roster name for participants (PRV-02).

Names are PROHIBITED on the tablet and in VPS logs; the master roster is
the one sanctioned home, and the admin registry is it. Server-side only:

- the roster manifest still derives display_label from the participant
  code (roster.py never reads this column);
- the WFP / M&E Excel exports stay codes-only (§04);
- audit rows record the FIELD touched, never the name value.

Revision ID: 0016
Revises: 0015
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "participants", sa.Column("display_name", sa.String(120), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("participants", "display_name")
