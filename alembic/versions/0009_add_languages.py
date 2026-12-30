"""languages: governed narration-language catalogue

Additive-only: one new table (languages), seeded with the programme's two
approved narration languages. The catalogue is the single source of which
languages exist; module_assets count against it via the same string codes
(no FK by design — the asset path predates the catalogue and the codes are
contract-stable). GET /admin/languages keeps its old field names
(language, asset_count) and gains label/status/updated_at_utc.

Revision ID: 0009
Revises: 0008
Create Date: 2027-01-02
"""
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Approved narration languages (programme brief §02): Samburu first —
# the field voice — with Swahili as the approved secondary.
LANGUAGE_SEED_ROWS: list[dict[str, str]] = [
    {
        "code": "samburu",
        "label": "Samburu",
        "status": "active",
        "notes": "Primary field narration language for all three audiences.",
    },
    {
        "code": "sw",
        "label": "Swahili",
        "status": "active",
        "notes": "Approved secondary language for facilitator reference.",
    },
]


def upgrade() -> None:
    op.create_table(
        "languages",
        sa.Column("code", sa.String(16), primary_key=True),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("notes", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
    )

    now = datetime.now(UTC)
    languages_table = sa.table(
        "languages",
        sa.column("code", sa.String),
        sa.column("label", sa.String),
        sa.column("status", sa.String),
        sa.column("notes", sa.Text),
        sa.column("created_at_utc", sa.DateTime(timezone=True)),
        sa.column("updated_at_utc", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        languages_table,
        [
            {
                "code": r["code"],
                "label": r["label"],
                "status": r["status"],
                "notes": r["notes"],
                "created_at_utc": now,
                "updated_at_utc": now,
            }
            for r in LANGUAGE_SEED_ROWS
        ],
    )


def downgrade() -> None:
    op.drop_table("languages")
