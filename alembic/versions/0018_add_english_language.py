"""languages: add programme English

Additive-only: one catalogue row. Samburu stays the field voice, Swahili
the approved secondary; English joins for review, the facilitator guide
and partner QA. Asset uploads accept the code the moment the literal
widens; the row makes the catalogue agree. Idempotent INSERT: an admin
may have already added the code by hand.

Revision ID: 0018
Revises: 0017
Create Date: 2027-01-01
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO languages (code, label, status, notes, created_at_utc, updated_at_utc)
        VALUES (
            'en',
            'English',
            'active',
            'Programme English for review, facilitator guide and partner QA.',
            now(),
            now()
        )
        ON CONFLICT (code) DO NOTHING
        """
    )


def downgrade() -> None:
    # Assets uploaded as 'en' keep their rows; only the catalogue entry goes.
    op.execute("DELETE FROM languages WHERE code = 'en'")
