"""MIL01 learning content screen (design p13 course content).

The walkthrough's course content screen sits between the character
montage and the guided discussions: the facilitator walks the module's
deck as teaching flashcards (tap a card, discuss, flip to reveal), no
turn marking. The registry had no block for it, so the module jumped
from the video straight into discussion.

This inserts the m1-b4b learning_content row (game_ref slot, the deck
authored in game authoring) and shifts MIL01's later blocks up one
order so the admin's screen list matches the tablet's flow:
b5 5->6, b5b 6->7, b6 7->8, b7 8->9.

Revision ID: 0022
Revises: 0021
"""
from __future__ import annotations

import json

import sqlalchemy as sa

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

LEARNING_ROW_SLOTS = [
    {
        "field": "game_ref",
        "order": 1,
        "type": "game_ref",
        "required": True,
        "label": "Learning content deck (authored in game authoring)",
        "expected_key": None,
        "children": [],
    }
]


def upgrade() -> None:
    bind = op.get_bind()

    exists = bind.execute(
        sa.text(
            "SELECT 1 FROM module_screens "
            "WHERE module_code = 'MIL01' AND block_id = 'm1-b4b'"
        )
    ).fetchone()
    if not exists:
        # The id primary key has a PYTHON-side default only; raw SQL must
        # generate it (the 0017 pattern: gen_random_uuid).
        bind.execute(
            sa.text(
                "INSERT INTO module_screens "
                "(id, module_code, block_id, block_order, block_type, label_en, "
                " slots, created_at_utc, updated_at_utc) "
                "VALUES (gen_random_uuid()::text, 'MIL01', 'm1-b4b', 5, "
                "'learning_content', 'Block 5: Learning Content', "
                "(:slots)::jsonb, now(), now())"
            ),
            {"slots": json.dumps(LEARNING_ROW_SLOTS)},
        )

    # Shift MIL01's later blocks so the ordering stays one-per-position.
    for block_id, old_order, new_order in [
        ("m1-b5", 5, 6),
        ("m1-b5b", 6, 7),
        ("m1-b6", 7, 8),
        ("m1-b7", 8, 9),
    ]:
        bind.execute(
            sa.text(
                "UPDATE module_screens SET block_order = :new_order "
                "WHERE module_code = 'MIL01' AND block_id = :block_id "
                "AND block_order = :old_order"
            ),
            {
                "new_order": new_order,
                "block_id": block_id,
                "old_order": old_order,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "DELETE FROM module_screens "
            "WHERE module_code = 'MIL01' AND block_id = 'm1-b4b'"
        )
    )
    for block_id, old_order, new_order in [
        ("m1-b5", 5, 6),
        ("m1-b5b", 6, 7),
        ("m1-b6", 7, 8),
        ("m1-b7", 8, 9),
    ]:
        bind.execute(
            sa.text(
                "UPDATE module_screens SET block_order = :old_order "
                "WHERE module_code = 'MIL01' AND block_id = :block_id "
                "AND block_order = :new_order"
            ),
            {
                "old_order": old_order,
                "block_id": block_id,
                "new_order": new_order,
            },
        )
