"""Facilitators carry the numeric code they type on the tablet keypad.

The tablet login screen (walkthrough 03) is a DIGIT keypad — facilitators
enter a short numeric code, never "FAC-001"-style identifiers. The admin
provisions that code per facilitator (login_code); the roster manifest
serves it as `code` while `reference` keeps the stable facilitator_code.

Revision ID: 0014
Revises: 0013
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("facilitators", sa.Column("login_code", sa.String(8), nullable=True))


def downgrade() -> None:
    op.drop_column("facilitators", "login_code")
