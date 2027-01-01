"""Closing jingle slot on every promise-close screen (content registry).

The design's session close is: household action round -> a dedicated
JINGLE screen (Play jingle / Replay, design p14) -> the thank-you
checklist. The registry had no place to author the jingle audio; this
adds an optional jingle_audio slot (key jingle_audio_<block>) to every
promise_close block. Optional: no upload means the tablet skips the
jingle screen and goes straight from the promise round to the
checklist, exactly like today.

Reads slots in both wire shapes (JSONB lists, TEXT strings) - the
0019 lesson, pinned by tests/test_migration_0019.py.

Revision ID: 0021
Revises: 0020
"""
from __future__ import annotations

import json

import sqlalchemy as sa

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

JINGLE_SLOT_LABEL = (
    "Closing jingle audio (plays on the jingle screen before the checklist)"
)


def _as_slots(value: object) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _jingle_slot(block_id: str) -> dict[str, object]:
    return {
        "field": "jingle_audio",
        "order": 99,  # re-normalized below against the row's own slots
        "type": "audio",
        "required": False,
        "label": JINGLE_SLOT_LABEL,
        "expected_key": f"jingle_audio_{block_id.replace('-', '_')}",
        "children": [],
    }


def upgrade() -> None:
    rows = op.get_bind().execute(
        sa.text(
            "SELECT module_code, block_id, block_type, slots "
            "FROM module_screens WHERE block_type = 'promise_close'"
        )
    ).fetchall()
    for module_code, block_id, _block_type, slots_value in rows:
        slots = _as_slots(slots_value)
        if any(s.get("field") == "jingle_audio" for s in slots):
            continue
        slot = _jingle_slot(block_id)
        slot["order"] = max((s.get("order", 0) for s in slots), default=0) + 1
        op.get_bind().execute(
            sa.text(
                "UPDATE module_screens SET slots = :slots "
                "WHERE module_code = :module_code AND block_id = :block_id"
            ),
            {
                "slots": json.dumps([*slots, slot]),
                "module_code": module_code,
                "block_id": block_id,
            },
        )


def downgrade() -> None:
    rows = op.get_bind().execute(
        sa.text("SELECT module_code, block_id, slots FROM module_screens")
    ).fetchall()
    for module_code, block_id, slots_value in rows:
        slots = _as_slots(slots_value)
        kept = [s for s in slots if s.get("field") != "jingle_audio"]
        if kept == slots:
            continue
        op.get_bind().execute(
            sa.text(
                "UPDATE module_screens SET slots = :slots "
                "WHERE module_code = :module_code AND block_id = :block_id"
            ),
            {
                "slots": json.dumps(kept),
                "module_code": module_code,
                "block_id": block_id,
            },
        )
