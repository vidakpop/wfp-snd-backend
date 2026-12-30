# ruff: noqa: E501
"""module screens: the session-flow screen registry (admin-visible)

Additive-only: one new table seeded from the approved mobile manifest
structure (src/fixtures/mil/v1 manifest — the tablet contract; 47
blocks across the six MIL modules). Each block declares its slots with
the canonical asset_key convention: <field>_<block_id> (e.g.
video_file_m1_b4). Husbands/PBW modules seed when their manifests land.
Coverage is computed live against module_assets — never stored.

Revision ID: 0011
Revises: 0010
Create Date: 2027-01-02
"""
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCREEN_SEED_ROWS = [
    {"module_code": 'MIL01', "block_id": 'm1-b1', "block_order": 1, "block_type": 'welcome', "label_en": 'Block 1: Welcome',
     "slots": [
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b2', "block_order": 2, "block_type": 'house_rules', "label_en": 'Block 2: House Rules',
     "slots": [
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b3', "block_order": 3, "block_type": 'icebreaker', "label_en": 'Block 3: Icebreaker',
     "slots": [
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b4', "block_order": 4, "block_type": 'story', "label_en": 'Block 4: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m1_b4',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m1_b4', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m1_b4', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b5', "block_order": 5, "block_type": 'discuss', "label_en": 'Block 5: Discuss',
     "slots": [
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b5b', "block_order": 6, "block_type": 'discuss', "label_en": 'Block 6: Discuss',
     "slots": [
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b6', "block_order": 7, "block_type": 'game', "label_en": 'Block 7: Game',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
        ]},
    {"module_code": 'MIL01', "block_id": 'm1-b7', "block_order": 8, "block_type": 'promise_close', "label_en": 'Block 8: Promise Close',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
            {"field": 'endboard_audio', "order": 2, "type": 'audio', "required": True, "label": 'Closing endboard audio', "expected_key": 'endboard_audio_m1_b7',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m1_b7', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b1', "block_order": 1, "block_type": 'welcome', "label_en": 'Block 1: Welcome',
     "slots": [
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b2', "block_order": 2, "block_type": 'house_rules', "label_en": 'Block 2: House Rules',
     "slots": [
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b3', "block_order": 3, "block_type": 'recap', "label_en": 'Block 3: Recap',
     "slots": [
            {"field": 'prompt_audio', "order": 1, "type": 'audio', "required": True, "label": 'Recap prompt audio', "expected_key": 'prompt_audio_m2_b3',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m2_b3', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b4', "block_order": 4, "block_type": 'story', "label_en": 'Block 4: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m2_b4',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m2_b4', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m2_b4', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b5', "block_order": 5, "block_type": 'game', "label_en": 'Block 5: Game',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b6', "block_order": 6, "block_type": 'story', "label_en": 'Block 6: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m2_b6',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m2_b6', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m2_b6', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b7', "block_order": 7, "block_type": 'reflect', "label_en": 'Block 7: Reflect',
     "slots": [
        ]},
    {"module_code": 'MIL02', "block_id": 'm2-b8', "block_order": 8, "block_type": 'promise_close', "label_en": 'Block 8: Promise Close',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
            {"field": 'endboard_audio', "order": 2, "type": 'audio', "required": True, "label": 'Closing endboard audio', "expected_key": 'endboard_audio_m2_b8',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m2_b8', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b1', "block_order": 1, "block_type": 'welcome', "label_en": 'Block 1: Welcome',
     "slots": [
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b2', "block_order": 2, "block_type": 'house_rules', "label_en": 'Block 2: House Rules',
     "slots": [
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b3', "block_order": 3, "block_type": 'recap', "label_en": 'Block 3: Recap',
     "slots": [
            {"field": 'prompt_audio', "order": 1, "type": 'audio', "required": True, "label": 'Recap prompt audio', "expected_key": 'prompt_audio_m3_b3',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m3_b3', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b4', "block_order": 4, "block_type": 'story', "label_en": 'Block 4: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m3_b4',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m3_b4', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m3_b4', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b5', "block_order": 5, "block_type": 'game', "label_en": 'Block 5: Game',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b6', "block_order": 6, "block_type": 'reflect', "label_en": 'Block 6: Reflect',
     "slots": [
        ]},
    {"module_code": 'MIL03', "block_id": 'm3-b7', "block_order": 7, "block_type": 'promise_close', "label_en": 'Block 7: Promise Close',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
            {"field": 'endboard_audio', "order": 2, "type": 'audio', "required": True, "label": 'Closing endboard audio', "expected_key": 'endboard_audio_m3_b7',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m3_b7', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b1', "block_order": 1, "block_type": 'welcome', "label_en": 'Block 1: Welcome',
     "slots": [
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b2', "block_order": 2, "block_type": 'house_rules', "label_en": 'Block 2: House Rules',
     "slots": [
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b3', "block_order": 3, "block_type": 'recap', "label_en": 'Block 3: Recap',
     "slots": [
            {"field": 'prompt_audio', "order": 1, "type": 'audio', "required": True, "label": 'Recap prompt audio', "expected_key": 'prompt_audio_m4_b3',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m4_b3', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b4', "block_order": 4, "block_type": 'story', "label_en": 'Block 4: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m4_b4',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m4_b4', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m4_b4', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b5', "block_order": 5, "block_type": 'story', "label_en": 'Block 5: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m4_b5',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m4_b5', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m4_b5', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b6', "block_order": 6, "block_type": 'game', "label_en": 'Block 6: Game',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b7', "block_order": 7, "block_type": 'reflect', "label_en": 'Block 7: Reflect',
     "slots": [
        ]},
    {"module_code": 'MIL04', "block_id": 'm4-b8', "block_order": 8, "block_type": 'promise_close', "label_en": 'Block 8: Promise Close',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
            {"field": 'endboard_audio', "order": 2, "type": 'audio', "required": True, "label": 'Closing endboard audio', "expected_key": 'endboard_audio_m4_b8',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m4_b8', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b1', "block_order": 1, "block_type": 'welcome', "label_en": 'Block 1: Welcome',
     "slots": [
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b2', "block_order": 2, "block_type": 'house_rules', "label_en": 'Block 2: House Rules',
     "slots": [
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b3', "block_order": 3, "block_type": 'recap', "label_en": 'Block 3: Recap',
     "slots": [
            {"field": 'prompt_audio', "order": 1, "type": 'audio', "required": True, "label": 'Recap prompt audio', "expected_key": 'prompt_audio_m5_b3',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m5_b3', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b4', "block_order": 4, "block_type": 'story', "label_en": 'Block 4: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m5_b4',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m5_b4', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m5_b4', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b6', "block_order": 5, "block_type": 'story', "label_en": 'Block 5: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m5_b6',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m5_b6', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m5_b6', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b5', "block_order": 6, "block_type": 'game', "label_en": 'Block 6: Game',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b7', "block_order": 7, "block_type": 'reflect', "label_en": 'Block 7: Reflect',
     "slots": [
        ]},
    {"module_code": 'MIL05', "block_id": 'm5-b8', "block_order": 8, "block_type": 'promise_close', "label_en": 'Block 8: Promise Close',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
            {"field": 'endboard_audio', "order": 2, "type": 'audio', "required": True, "label": 'Closing endboard audio', "expected_key": 'endboard_audio_m5_b8',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m5_b8', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b1', "block_order": 1, "block_type": 'welcome', "label_en": 'Block 1: Welcome',
     "slots": [
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b2', "block_order": 2, "block_type": 'house_rules', "label_en": 'Block 2: House Rules',
     "slots": [
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b3', "block_order": 3, "block_type": 'recap', "label_en": 'Block 3: Recap',
     "slots": [
            {"field": 'prompt_audio', "order": 1, "type": 'audio', "required": True, "label": 'Recap prompt audio', "expected_key": 'prompt_audio_m6_b3',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m6_b3', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b4', "block_order": 4, "block_type": 'story', "label_en": 'Block 4: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m6_b4',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m6_b4', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m6_b4', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b5', "block_order": 5, "block_type": 'story', "label_en": 'Block 5: Story',
     "slots": [
            {"field": 'video_file', "order": 1, "type": 'video', "required": True, "label": 'Story video', "expected_key": 'video_file_m6_b5',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m6_b5', "children": []},
                        {"field": 'captions', "order": 2, "type": 'document', "required": False, "label": 'Subtitles (WebVTT)', "expected_key": 'captions_m6_b5', "children": []},
                    ]},
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b6', "block_order": 6, "block_type": 'game', "label_en": 'Block 6: Game',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b7', "block_order": 7, "block_type": 'reflect', "label_en": 'Block 7: Reflect',
     "slots": [
        ]},
    {"module_code": 'MIL06', "block_id": 'm6-b8', "block_order": 8, "block_type": 'promise_close', "label_en": 'Block 8: Promise Close',
     "slots": [
            {"field": 'game_ref', "order": 1, "type": 'game_ref', "required": True, "label": 'Game deck (authored in game authoring)', "expected_key": None,
             "children": []},
            {"field": 'endboard_audio', "order": 2, "type": 'audio', "required": True, "label": 'Closing endboard audio', "expected_key": 'endboard_audio_m6_b8',
             "children": [
                        {"field": 'transcript', "order": 1, "type": 'document', "required": False, "label": 'Transcript', "expected_key": 'transcript_m6_b8', "children": []},
                    ]},
        ]},
]


def upgrade() -> None:
    from sqlalchemy.dialects import postgresql

    slots_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.create_table(
        "module_screens",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("module_code", sa.String(16), sa.ForeignKey("modules.module_code"), nullable=False),
        sa.Column("block_id", sa.String(16), nullable=False),
        sa.Column("block_order", sa.Integer(), nullable=False),
        sa.Column("block_type", sa.String(32), nullable=False),
        sa.Column("label_en", sa.String(120), nullable=False),
        sa.Column("slots", slots_type, nullable=False),
        sa.Column("created_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at_utc", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("module_code", "block_id"),
    )
    op.create_index("ix_module_screens_module_code", "module_screens", ["module_code"])

    import uuid

    now = datetime.now(UTC)
    table = sa.table(
        "module_screens",
        sa.column("id", sa.String),
        sa.column("module_code", sa.String),
        sa.column("block_id", sa.String),
        sa.column("block_order", sa.Integer),
        sa.column("block_type", sa.String),
        sa.column("label_en", sa.String),
        sa.column("slots", sa.JSON),
        sa.column("created_at_utc", sa.DateTime(timezone=True)),
        sa.column("updated_at_utc", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        table,
        [
            {
                "id": str(uuid.uuid4()),
                "module_code": r["module_code"],
                "block_id": r["block_id"],
                "block_order": r["block_order"],
                "block_type": r["block_type"],
                "label_en": r["label_en"],
                "slots": r["slots"],
                "created_at_utc": now,
                "updated_at_utc": now,
            }
            for r in SCREEN_SEED_ROWS
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_module_screens_module_code", table_name="module_screens")
    op.drop_table("module_screens")
