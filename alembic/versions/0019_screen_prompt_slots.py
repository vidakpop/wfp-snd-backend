"""Session prompt + guide-audio slots (content registry refresh).

The tablet renders facilitator discussion prompts on icebreaker, story,
discuss, recap and reflect screens, and a per-screen guide voice on
welcome and house-rules screens; until now those had NO registry slots,
so the copy lived only in the bundled fixture manifest and the admin had
no place to author it.

This adds, for every existing module_screens row:

- prompts_<block_id> (document, optional): plain text, one discussion
  prompt per line. The tablet downloads it with the module package and
  renders the lines instead of the fixture prompts; no upload means the
  fixture copy keeps running (coverage shows the gap in the admin
  workspace exactly like transcripts today).
- welcome_audio_<b1> / house_rules_audio_<b2> (audio, optional): the
  welcome and house-rules screens' own guide voice, same fallback rule.

The transform is computed from each row's CURRENT slots (seeded by
0011/0017), so it is idempotent: rows that already carry the new fields
keep them untouched.

Revision ID: 0019
Revises: 0018
"""
from __future__ import annotations

import json

import sqlalchemy as sa

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

PROMPT_TYPES = {"icebreaker", "story", "discuss", "recap", "reflect"}


def _as_slots(value: object) -> list:
    """Read a row's slots in EITHER wire shape: PostgreSQL JSONB columns
    come back from the driver already parsed (a list), SQLite TEXT columns
    come back as a JSON string. Treating a list as a string to parse is
    the data-loss bug 0020 repairs: the except-path silently emptied
    slots and rows that gained a field were rewritten WITHOUT their
    originals (story blocks lost video_file, recaps lost prompt_audio).
    """
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _upgraded_slots(block_type: str, block_id: str, slots: list) -> list:
    out = [dict(s) for s in slots]
    fields = {s["field"] for s in out}
    next_order = max((s["order"] for s in out), default=0) + 1
    norm = block_id.replace("-", "_")
    if block_type == "welcome" and "welcome_audio" not in fields:
        out.append({
            "field": "welcome_audio", "order": next_order, "type": "audio",
            "required": False, "label": "Welcome screen guide audio",
            "expected_key": f"welcome_audio_{norm}", "children": [],
        })
        next_order += 1
    if block_type == "house_rules" and "house_rules_audio" not in fields:
        out.append({
            "field": "house_rules_audio", "order": next_order, "type": "audio",
            "required": False, "label": "House rules screen guide audio",
            "expected_key": f"house_rules_audio_{norm}", "children": [],
        })
        next_order += 1
    if block_type in PROMPT_TYPES and "prompts" not in fields:
        out.append({
            "field": "prompts", "order": next_order, "type": "document",
            "required": False,
            "label": "Discussion prompts (plain text, one prompt per line)",
            "expected_key": f"prompts_{norm}", "children": [],
        })
    return out


def upgrade() -> None:
    rows = op.get_bind().execute(
        sa.text(
            "SELECT module_code, block_id, block_type, slots "
            "FROM module_screens"
        )
    ).fetchall()
    for module_code, block_id, block_type, slots_value in rows:
        slots = _as_slots(slots_value)
        new_slots = _upgraded_slots(block_type, block_id, slots)
        if new_slots == slots:
            continue
        op.get_bind().execute(
            sa.text(
                "UPDATE module_screens SET slots = :slots "
                "WHERE module_code = :module_code AND block_id = :block_id"
            ),
            {
                "slots": json.dumps(new_slots),
                "module_code": module_code,
                "block_id": block_id,
            },
        )


def downgrade() -> None:
    """Remove the fields this migration added, keep everything else.

    Rows that never had the new fields are left untouched, so a downgrade
    after an upgrade returns the registry to its 0018 shape.
    """
    drop_fields = {"prompts", "welcome_audio", "house_rules_audio"}
    rows = op.get_bind().execute(
        sa.text(
            "SELECT module_code, block_id, slots FROM module_screens"
        )
    ).fetchall()
    for module_code, block_id, slots_value in rows:
        slots = _as_slots(slots_value)
        kept = [s for s in slots if s.get("field") not in drop_fields]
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
