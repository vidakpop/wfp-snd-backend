"""module games: admin-controlled module→game mapping + deck authoring

Additive-only: one new table (module_games). The seed rows are the approved
developer-brief v1.2 game mapping (M1 G01, M2 G03, M3 G04, M4 G02, M5 G04,
M6 G02 + G05 across the six group modules for both facilitator audiences —
PBW modules author their own activities later, so none seed there). Decks
seed EMPTY (cards: []) — structure now, media + cards authored in the admin.
Every seeded row is active=True; the tablet packager only ships decks whose
module is published.

Revision ID: 0008
Revises: 0007
Create Date: 2027-01-02
"""
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Approved game mapping (developer brief v1.2): module → (game, order).
GAME_SEED_ROWS: list[dict[str, object]] = [
    {"module_code": "MIL01", "game_code": "G01", "order_in_module": 1},
    {"module_code": "MIL01", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL02", "game_code": "G03", "order_in_module": 1},
    {"module_code": "MIL02", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL03", "game_code": "G04", "order_in_module": 1},
    {"module_code": "MIL03", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL04", "game_code": "G02", "order_in_module": 1},
    {"module_code": "MIL04", "game_code": "G04", "order_in_module": 2},
    {"module_code": "MIL05", "game_code": "G04", "order_in_module": 1},
    {"module_code": "MIL05", "game_code": "G05", "order_in_module": 2},
    {"module_code": "MIL06", "game_code": "G02", "order_in_module": 1},
    {"module_code": "HUSB01", "game_code": "G01", "order_in_module": 1},
    {"module_code": "HUSB01", "game_code": "G05", "order_in_module": 2},
    {"module_code": "HUSB02", "game_code": "G03", "order_in_module": 1},
    {"module_code": "HUSB03", "game_code": "G04", "order_in_module": 1},
    {"module_code": "HUSB04", "game_code": "G02", "order_in_module": 1},
    {"module_code": "HUSB05", "game_code": "G04", "order_in_module": 1},
    {"module_code": "HUSB06", "game_code": "G02", "order_in_module": 1},
]

EMPTY_DECK = {"instruction_audio_asset_key": None, "categories": [], "cards": []}


def upgrade() -> None:
    import uuid

    from sqlalchemy.dialects import postgresql

    deck_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.create_table(
        "module_games",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "module_code",
            sa.String(16),
            sa.ForeignKey("modules.module_code"),
            nullable=False,
        ),
        sa.Column("game_code", sa.String(4), nullable=False),
        sa.Column("deck", deck_type, nullable=False),
        sa.Column(
            "order_in_module", sa.Integer(), nullable=False, server_default=sa.text("1")
        ),
        sa.Column(
            "active", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("module_code", "game_code"),
    )
    op.create_index("ix_module_games_module_code", "module_games", ["module_code"])

    # Approved mapping seed — same rows in every environment (see 0007's
    # module seed for the pattern; the bulk-insert columns mirror the real
    # timezone-aware types, which asyncpg requires for timestamptz).
    now = datetime.now(UTC)
    games_table = sa.table(
        "module_games",
        sa.column("id", sa.String),
        sa.column("module_code", sa.String),
        sa.column("game_code", sa.String),
        sa.column("deck", sa.JSON),
        sa.column("order_in_module", sa.Integer),
        sa.column("active", sa.Boolean),
        sa.column("created_at_utc", sa.DateTime(timezone=True)),
        sa.column("updated_at_utc", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        games_table,
        [
            {
                "id": str(uuid.uuid4()),
                "module_code": str(r["module_code"]),
                "game_code": str(r["game_code"]),
                "deck": dict(EMPTY_DECK),
                "order_in_module": int(str(r["order_in_module"])),
                "active": True,
                "created_at_utc": now,
                "updated_at_utc": now,
            }
            for r in GAME_SEED_ROWS
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_module_games_module_code", table_name="module_games")
    op.drop_table("module_games")
