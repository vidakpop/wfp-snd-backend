"""Participants carry an optional register PIN.

The tablet register (walkthrough 04) shows "Participant NN · PIN xxxx" when
the programme provisions PINs. PINs are OPTIONAL: a NULL pin_display means
the admin has not provisioned a PIN for that participant and the register
hides the PIN affordance for them (the register itself never requires a
participant PIN — attendance is the facilitator's tap, not a login).

Revision ID: 0013
Revises: 0012
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("participants", sa.Column("pin_display", sa.String(12), nullable=True))


def downgrade() -> None:
    op.drop_column("participants", "pin_display")
