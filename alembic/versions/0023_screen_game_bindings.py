"""Screen-to-deck bindings become data (game_ref slot game_code).

Which deck a game-capable screen runs used to live only in the tablet's
bundled fixture manifest; the admin now owns it (PATCH
/admin/modules/{code}/screens/{block_id} with game_code, published into
the package manifest's blocks[].game_ref). This migration stamps the
current shipped bindings onto existing rows so a converged environment
serves the exact session the APK ran before the binding became editable:

- MIL01 m1-b4b (learning content) -> G01 Flip & Discover
- MIL01 m1-b6 (game)              -> G01 Flip & Discover
- MIL01 m1-b7 (promise close)    -> G05 Family Promise
- MIL06 m6-b6 (game)              -> G02 What Happens Next?

The stamp is guarded by module_games: a binding whose deck is not
mapped stays unbound (the tablet falls back to its fixture deck for
that screen) instead of publishing a dangling reference. Idempotent:
rows that already carry the binding keep it.

Revision ID: 0023
Revises: 0022
"""
from __future__ import annotations

import json

import sqlalchemy as sa

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

# Mirrors app.services.content_registry.SCREEN_GAME_BINDINGS; inlined
# so the migration never drifts with future registry edits.
BINDINGS: dict[tuple[str, str], str] = {
    ("MIL01", "m1-b4b"): "G01",
    ("MIL01", "m1-b6"): "G01",
    ("MIL01", "m1-b7"): "G05",
    ("MIL06", "m6-b6"): "G02",
}


def _as_slots(value: object) -> list:
    """JSONB columns arrive parsed (list); SQLite TEXT arrives as a JSON
    string. Same wire-shape tolerance as 0019/0020."""
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def upgrade() -> None:
    bind = op.get_bind()
    mapped = {
        (module_code, game_code)
        for module_code, game_code in bind.execute(
            sa.text("SELECT module_code, game_code FROM module_games")
        ).fetchall()
    }
    rows = bind.execute(
        sa.text("SELECT module_code, block_id, slots FROM module_screens")
    ).fetchall()
    for module_code, block_id, slots_value in rows:
        binding = BINDINGS.get((module_code, block_id))
        if binding is None or (module_code, binding) not in mapped:
            continue
        slots = _as_slots(slots_value)
        changed = False
        for slot in slots:
            if slot.get("type") == "game_ref" and slot.get("game_code") != binding:
                slot["game_code"] = binding
                changed = True
        if not changed:
            continue
        bind.execute(
            sa.text(
                "UPDATE module_screens SET slots = :slots "
                "WHERE module_code = :module_code AND block_id = :block_id"
            ),
            {
                "slots": json.dumps(slots),
                "module_code": module_code,
                "block_id": block_id,
            },
        )


def downgrade() -> None:
    """Drop the game_code stamp this migration added, keep the rest."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT module_code, block_id, slots FROM module_screens")
    ).fetchall()
    for module_code, block_id, slots_value in rows:
        if (module_code, block_id) not in BINDINGS:
            continue
        slots = _as_slots(slots_value)
        changed = False
        for slot in slots:
            if slot.get("type") == "game_ref" and "game_code" in slot:
                slot.pop("game_code")
                changed = True
        if not changed:
            continue
        bind.execute(
            sa.text(
                "UPDATE module_screens SET slots = :slots "
                "WHERE module_code = :module_code AND block_id = :block_id"
            ),
            {
                "slots": json.dumps(slots),
                "module_code": module_code,
                "block_id": block_id,
            },
        )
