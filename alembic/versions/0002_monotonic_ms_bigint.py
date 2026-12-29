"""sync_batches.monotonic_ms INTEGER -> BIGINT

The mobile wall-clock fallback stamps monotonic_ms with epoch-milliseconds
(13 digits) until the native SystemClock.elapsedRealtime() module ships;
PostgreSQL int32 overflows and the whole batch ingest 500s. Found live
during on-device emulator testing against the local FastAPI.

Revision ID: 0002_monotonic_bigint
Revises: 0001_initial
"""

import sqlalchemy as sa

from alembic import op

revision = "0002_monotonic_bigint"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "sync_batches",
        "monotonic_ms",
        type_=sa.BigInteger(),
        existing_type=sa.Integer(),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "sync_batches",
        "monotonic_ms",
        type_=op.sa.Integer(),
        existing_type=sa.BigInteger(),
        existing_nullable=False,
    )
