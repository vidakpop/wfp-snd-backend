"""Module course-map card slot (content registry seed).

The tablet's module-select screen shows one card per module: character
art under a teal number badge today, the admin-uploaded cover once one
exists. This registers that card as a first-class screen per module so:

- the admin's "Session screens" section answers "which screen does this
  upload map to" for the card (block_id 'card', order 0 — it renders
  before every session block);
- staff upload the cover against the canonical key 'module_cover' and
  the module's title audio (the guide voice the tablet plays on the
  course map) against 'module_title_audio', with live per-language
  coverage on both slots, exactly like story video and recap audio;
- publish packages already carry every module asset, so an uploaded
  cover flows to tablets with zero packager changes.

Idempotent by (module_code, block_id): environments that already have
the row keep theirs untouched.

Revision ID: 0017
Revises: 0016
"""
from __future__ import annotations

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_SLOTS = (
    '[{"field": "cover_image", "order": 1, "type": "image", "required": true, '
    '"label": "Card cover image", "expected_key": "module_cover", "children": []},'
    ' {"field": "title_audio", "order": 2, "type": "audio", "required": true, '
    '"label": "Module title audio (the course-map guide voice)", '
    '"expected_key": "module_title_audio", '
    '"children": [{"field": "transcript", "order": 1, "type": "document", '
    '"required": false, "label": "Transcript", '
    '"expected_key": "module_title_transcript"}]}]'
)


def upgrade() -> None:
    op.execute(
        sa.text(
            "INSERT INTO module_screens"
            " (id, module_code, block_id, block_order, block_type, label_en,"
            "  slots, created_at_utc, updated_at_utc)"
            " SELECT gen_random_uuid()::text, m.module_code, 'card', 0,"
            " 'module_card', 'Course map card', (:slots)::jsonb,"
            " now(), now()"
            " FROM modules m"
            " WHERE NOT EXISTS ("
            "   SELECT 1 FROM module_screens ms"
            "   WHERE ms.module_code = m.module_code AND ms.block_id = 'card')"
        ).bindparams(sa.bindparam("slots", value=_SLOTS))
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM module_screens WHERE block_type = 'module_card'")
    )
