# ruff: noqa: E501
"""Canonical content registry facts, approved seed rows + the MIL06 gate.

The module seed below IS the approved master curriculum spec (audience,
code, order, title), copied verbatim, never authored or edited here.
Migration 0007 inserts these rows so every environment (Neon, CI, local)
gets the same registry; tests apply them through ``seed_modules`` because
the test harness builds its schema from the ORM metadata, not migrations.

Content governance (non-negotiable):
- Titles are frozen strings from the approved spec. Engineering never
  invents, rewords or reorders curriculum content.
- MIL06 ("Recognising illness and seeking care for young children") is
  clinically sensitive: it stays ``publishable=False`` until programme
  sign-off. The gate is enforced in the API layer for every write path
  (create, patch, publish), data alone is not protection.
"""

from __future__ import annotations

import copy
import re

from sqlalchemy import select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Module

# Clinical gate: MIL06 may not become publishable, nor be published,
# until programme sign-off lifts the gate deliberately in code.
MIL06_MODULE_CODE = "MIL06"
MIL06_GATE_MESSAGE = "MIL06 stays locked until programme sign-off"

# One row per curriculum module: module_code, audience_track, module_order, title.
# Order matches the approved spec; all rows seed as draft / not publishable.
MODULE_SEED_ROWS: list[dict[str, object]] = [
    {"module_code": "MIL01", "audience_track": "MIL", "module_order": 1,
     "title": "Our Vision for a Happy, Healthy Family"},
    {"module_code": "MIL02", "audience_track": "MIL", "module_order": 2,
     "title": "Nutrition support for a healthy mother and a growing baby"},
    {"module_code": "MIL03", "audience_track": "MIL", "module_order": 3,
     "title": "Sharing the work, supporting the mother"},
    {"module_code": "MIL04", "audience_track": "MIL", "module_order": 4,
     "title": "Care that protects mother and baby"},
    {"module_code": "MIL05", "audience_track": "MIL", "module_order": 5,
     "title": "Caring for young children"},
    {"module_code": "MIL06", "audience_track": "MIL", "module_order": 6,
     "title": "Recognising illness and seeking care for young children"},
    {"module_code": "HUSB01", "audience_track": "HUSBAND", "module_order": 1,
     "title": "Family vision and using mobile money for family nutrition"},
    {"module_code": "HUSB02", "audience_track": "HUSBAND", "module_order": 2,
     "title": "Strong mother, healthy baby"},
    {"module_code": "HUSB03", "audience_track": "HUSBAND", "module_order": 3,
     "title": "How fathers support good family nutrition every day"},
    {"module_code": "HUSB04", "audience_track": "HUSBAND", "module_order": 4,
     "title": "Planning for a safe pregnancy and healthy child"},
    {"module_code": "HUSB05", "audience_track": "HUSBAND", "module_order": 5,
     "title": "Healthy borrowing for the family"},
    {"module_code": "HUSB06", "audience_track": "HUSBAND", "module_order": 6,
     "title": "How do we protect the women who give life?"},
    {"module_code": "PBW01", "audience_track": "PBW", "module_order": 1,
     "title": "Family vision and tablet care"},
    {"module_code": "PBW02", "audience_track": "PBW", "module_order": 2,
     "title": "Getting ready for M-PESA registration"},
    {"module_code": "PBW03", "audience_track": "PBW", "module_order": 3,
     "title": "Your phone is your bank"},
    {"module_code": "PBW04", "audience_track": "PBW", "module_order": 4,
     "title": "What can 300 KES buy?"},
    {"module_code": "PBW05", "audience_track": "PBW", "module_order": 5,
     "title": "Buying nutritious foods at the market"},
    {"module_code": "PBW06", "audience_track": "PBW", "module_order": 6,
     "title": "Savings for goals"},
    {"module_code": "PBW07", "audience_track": "PBW", "module_order": 7,
     "title": "Planning ahead for health and emergencies"},
    {"module_code": "PBW08", "audience_track": "PBW", "module_order": 8,
     "title": "Kitchen gardens"},
    {"module_code": "PBW09", "audience_track": "PBW", "module_order": 9,
     "title": "Eating enough during pregnancy and breastfeeding"},
    {"module_code": "PBW10", "audience_track": "PBW", "module_order": 10,
     "title": "Preparing one nutritious meal every day"},
    {"module_code": "PBW11", "audience_track": "PBW", "module_order": 11,
     "title": "Hygiene and sanitation"},
    {"module_code": "PBW12", "audience_track": "PBW", "module_order": 12,
     "title": "Mobility, agency, access and gender sensitivity"},
]


# Approved game mapping (developer brief v1.2): module → (game, order).
# Same rows as migration 0008, the admin authors decks on top of this
# structure; PBW household modules author their own activities later.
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


async def seed_modules(session: AsyncSession) -> None:
    """Insert any seed rows missing by module_code (idempotent).

    Test/dev helper: the migration owns production seeding; this mirrors it
    for environments whose schema is created straight from ORM metadata.
    """
    existing = set(
        await session.scalars(
            select(Module.module_code).where(
                Module.module_code.in_(
                    [str(row["module_code"]) for row in MODULE_SEED_ROWS]
                )
            )
        )
    )
    session.add_all(
        Module(
            module_code=str(row["module_code"]),
            audience_track=str(row["audience_track"]),
            module_order=int(row["module_order"]),  # type: ignore[arg-type]
            title=str(row["title"]),
            status="draft",
            publishable=False,
        )
        for row in MODULE_SEED_ROWS
        if str(row["module_code"]) not in existing
    )
    await session.commit()


async def seed_module_games(session: AsyncSession) -> None:
    """Insert the approved game-mapping rows missing by (module, game)
    (idempotent). Test/dev twin of migration 0008's seed, decks start
    EMPTY; the admin authors cards per module."""
    from app.models import ModuleGame

    existing = {
        (module_code, game_code)
        for module_code, game_code in (
            await session.execute(
                select(ModuleGame.module_code, ModuleGame.game_code)
            )
        ).all()
    }
    session.add_all(
        ModuleGame(
            module_code=str(row["module_code"]),
            game_code=str(row["game_code"]),
            deck=dict(EMPTY_DECK),
            order_in_module=int(row["order_in_module"]),  # type: ignore[arg-type]
            active=True,
        )
        for row in GAME_SEED_ROWS
        if (str(row["module_code"]), str(row["game_code"])) not in existing
    )
    await session.commit()


# -------------------------------------------------------------- languages ----

# Test/dev twin of migration 0009's seed, production seeds via Alembic.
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
    {
        "code": "en",
        "label": "English",
        "status": "active",
        "notes": "Programme English for review, facilitator guide and partner QA.",
    },
]


async def seed_languages(session: AsyncSession) -> None:
    """Insert the approved language rows missing by code (idempotent).

    Mirrors migration 0009 for environments whose schema is created
    straight from ORM metadata (tests, local dev create_all).
    """
    from app.models import Language

    existing = set(
        await session.scalars(
            select(Language.code).where(
                Language.code.in_(row["code"] for row in LANGUAGE_SEED_ROWS)
            )
        )
    )
    session.add_all(
        Language(
            code=row["code"],
            label=row["label"],
            status=row["status"],
            notes=row["notes"],
        )
        for row in LANGUAGE_SEED_ROWS
        if row["code"] not in existing
    )
    await session.commit()


# --------------------------------------------------------- module screens ----

# Test/dev twin of migration 0011's seed, production seeds via Alembic.
# Generated from the approved mobile manifest structure.
SCREEN_SEED_ROWS: list[dict[str, object]] = [{'module_code': 'MIL01', 'block_id': 'm1-b1', 'block_order': 1, 'block_type': 'welcome', 'label_en': 'Block 1: Welcome', 'slots': [{'field': 'welcome_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'Welcome screen guide audio', 'expected_key': 'welcome_audio_m1_b1', 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b2', 'block_order': 2, 'block_type': 'house_rules', 'label_en': 'Block 2: House Rules', 'slots': [{'field': 'house_rules_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'House rules screen guide audio', 'expected_key': 'house_rules_audio_m1_b2', 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b3', 'block_order': 3, 'block_type': 'icebreaker', 'label_en': 'Block 3: Icebreaker', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m1_b3', 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b4', 'block_order': 4, 'block_type': 'story', 'label_en': 'Block 4: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m1_b4', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m1_b4'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m1_b4'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m1_b4', 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b4b', 'block_order': 5, 'block_type': 'learning_content', 'label_en': 'Block 5: Learning Content', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Learning content deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b5', 'block_order': 6, 'block_type': 'discuss', 'label_en': 'Block 5: Discuss', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m1_b5', 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b5b', 'block_order': 7, 'block_type': 'discuss', 'label_en': 'Block 6: Discuss', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m1_b5b', 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b6', 'block_order': 8, 'block_type': 'game', 'label_en': 'Block 7: Game', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL01', 'block_id': 'm1-b7', 'block_order': 9, 'block_type': 'promise_close', 'label_en': 'Block 8: Promise Close', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}, {'field': 'endboard_audio', 'order': 2, 'type': 'audio', 'required': True, 'label': 'Closing endboard audio', 'expected_key': 'endboard_audio_m1_b7', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m1_b7'}]}, {'field': 'jingle_audio', 'order': 3, 'type': 'audio', 'required': False, 'label': 'Closing jingle audio (plays on the jingle screen before the checklist)', 'expected_key': 'jingle_audio_m1_b7', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b1', 'block_order': 1, 'block_type': 'welcome', 'label_en': 'Block 1: Welcome', 'slots': [{'field': 'welcome_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'Welcome screen guide audio', 'expected_key': 'welcome_audio_m2_b1', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b2', 'block_order': 2, 'block_type': 'house_rules', 'label_en': 'Block 2: House Rules', 'slots': [{'field': 'house_rules_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'House rules screen guide audio', 'expected_key': 'house_rules_audio_m2_b2', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b3', 'block_order': 3, 'block_type': 'recap', 'label_en': 'Block 3: Recap', 'slots': [{'field': 'prompt_audio', 'order': 1, 'type': 'audio', 'required': True, 'label': 'Recap prompt audio', 'expected_key': 'prompt_audio_m2_b3', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m2_b3'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m2_b3', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b4', 'block_order': 4, 'block_type': 'story', 'label_en': 'Block 4: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m2_b4', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m2_b4'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m2_b4'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m2_b4', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b5', 'block_order': 5, 'block_type': 'game', 'label_en': 'Block 5: Game', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b6', 'block_order': 6, 'block_type': 'story', 'label_en': 'Block 6: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m2_b6', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m2_b6'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m2_b6'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m2_b6', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b7', 'block_order': 7, 'block_type': 'reflect', 'label_en': 'Block 7: Reflect', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m2_b7', 'children': []}]}, {'module_code': 'MIL02', 'block_id': 'm2-b8', 'block_order': 8, 'block_type': 'promise_close', 'label_en': 'Block 8: Promise Close', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}, {'field': 'endboard_audio', 'order': 2, 'type': 'audio', 'required': True, 'label': 'Closing endboard audio', 'expected_key': 'endboard_audio_m2_b8', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m2_b8'}]}, {'field': 'jingle_audio', 'order': 3, 'type': 'audio', 'required': False, 'label': 'Closing jingle audio (plays on the jingle screen before the checklist)', 'expected_key': 'jingle_audio_m2_b8', 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b1', 'block_order': 1, 'block_type': 'welcome', 'label_en': 'Block 1: Welcome', 'slots': [{'field': 'welcome_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'Welcome screen guide audio', 'expected_key': 'welcome_audio_m3_b1', 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b2', 'block_order': 2, 'block_type': 'house_rules', 'label_en': 'Block 2: House Rules', 'slots': [{'field': 'house_rules_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'House rules screen guide audio', 'expected_key': 'house_rules_audio_m3_b2', 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b3', 'block_order': 3, 'block_type': 'recap', 'label_en': 'Block 3: Recap', 'slots': [{'field': 'prompt_audio', 'order': 1, 'type': 'audio', 'required': True, 'label': 'Recap prompt audio', 'expected_key': 'prompt_audio_m3_b3', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m3_b3'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m3_b3', 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b4', 'block_order': 4, 'block_type': 'story', 'label_en': 'Block 4: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m3_b4', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m3_b4'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m3_b4'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m3_b4', 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b5', 'block_order': 5, 'block_type': 'game', 'label_en': 'Block 5: Game', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b6', 'block_order': 6, 'block_type': 'reflect', 'label_en': 'Block 6: Reflect', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m3_b6', 'children': []}]}, {'module_code': 'MIL03', 'block_id': 'm3-b7', 'block_order': 7, 'block_type': 'promise_close', 'label_en': 'Block 7: Promise Close', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}, {'field': 'endboard_audio', 'order': 2, 'type': 'audio', 'required': True, 'label': 'Closing endboard audio', 'expected_key': 'endboard_audio_m3_b7', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m3_b7'}]}, {'field': 'jingle_audio', 'order': 3, 'type': 'audio', 'required': False, 'label': 'Closing jingle audio (plays on the jingle screen before the checklist)', 'expected_key': 'jingle_audio_m3_b7', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b1', 'block_order': 1, 'block_type': 'welcome', 'label_en': 'Block 1: Welcome', 'slots': [{'field': 'welcome_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'Welcome screen guide audio', 'expected_key': 'welcome_audio_m4_b1', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b2', 'block_order': 2, 'block_type': 'house_rules', 'label_en': 'Block 2: House Rules', 'slots': [{'field': 'house_rules_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'House rules screen guide audio', 'expected_key': 'house_rules_audio_m4_b2', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b3', 'block_order': 3, 'block_type': 'recap', 'label_en': 'Block 3: Recap', 'slots': [{'field': 'prompt_audio', 'order': 1, 'type': 'audio', 'required': True, 'label': 'Recap prompt audio', 'expected_key': 'prompt_audio_m4_b3', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m4_b3'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m4_b3', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b4', 'block_order': 4, 'block_type': 'story', 'label_en': 'Block 4: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m4_b4', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m4_b4'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m4_b4'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m4_b4', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b5', 'block_order': 5, 'block_type': 'story', 'label_en': 'Block 5: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m4_b5', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m4_b5'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m4_b5'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m4_b5', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b6', 'block_order': 6, 'block_type': 'game', 'label_en': 'Block 6: Game', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b7', 'block_order': 7, 'block_type': 'reflect', 'label_en': 'Block 7: Reflect', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m4_b7', 'children': []}]}, {'module_code': 'MIL04', 'block_id': 'm4-b8', 'block_order': 8, 'block_type': 'promise_close', 'label_en': 'Block 8: Promise Close', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}, {'field': 'endboard_audio', 'order': 2, 'type': 'audio', 'required': True, 'label': 'Closing endboard audio', 'expected_key': 'endboard_audio_m4_b8', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m4_b8'}]}, {'field': 'jingle_audio', 'order': 3, 'type': 'audio', 'required': False, 'label': 'Closing jingle audio (plays on the jingle screen before the checklist)', 'expected_key': 'jingle_audio_m4_b8', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b1', 'block_order': 1, 'block_type': 'welcome', 'label_en': 'Block 1: Welcome', 'slots': [{'field': 'welcome_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'Welcome screen guide audio', 'expected_key': 'welcome_audio_m5_b1', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b2', 'block_order': 2, 'block_type': 'house_rules', 'label_en': 'Block 2: House Rules', 'slots': [{'field': 'house_rules_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'House rules screen guide audio', 'expected_key': 'house_rules_audio_m5_b2', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b3', 'block_order': 3, 'block_type': 'recap', 'label_en': 'Block 3: Recap', 'slots': [{'field': 'prompt_audio', 'order': 1, 'type': 'audio', 'required': True, 'label': 'Recap prompt audio', 'expected_key': 'prompt_audio_m5_b3', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m5_b3'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m5_b3', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b4', 'block_order': 4, 'block_type': 'story', 'label_en': 'Block 4: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m5_b4', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m5_b4'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m5_b4'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m5_b4', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b6', 'block_order': 5, 'block_type': 'story', 'label_en': 'Block 5: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m5_b6', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m5_b6'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m5_b6'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m5_b6', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b5', 'block_order': 6, 'block_type': 'game', 'label_en': 'Block 6: Game', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b7', 'block_order': 7, 'block_type': 'reflect', 'label_en': 'Block 7: Reflect', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m5_b7', 'children': []}]}, {'module_code': 'MIL05', 'block_id': 'm5-b8', 'block_order': 8, 'block_type': 'promise_close', 'label_en': 'Block 8: Promise Close', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}, {'field': 'endboard_audio', 'order': 2, 'type': 'audio', 'required': True, 'label': 'Closing endboard audio', 'expected_key': 'endboard_audio_m5_b8', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m5_b8'}]}, {'field': 'jingle_audio', 'order': 3, 'type': 'audio', 'required': False, 'label': 'Closing jingle audio (plays on the jingle screen before the checklist)', 'expected_key': 'jingle_audio_m5_b8', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b1', 'block_order': 1, 'block_type': 'welcome', 'label_en': 'Block 1: Welcome', 'slots': [{'field': 'welcome_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'Welcome screen guide audio', 'expected_key': 'welcome_audio_m6_b1', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b2', 'block_order': 2, 'block_type': 'house_rules', 'label_en': 'Block 2: House Rules', 'slots': [{'field': 'house_rules_audio', 'order': 1, 'type': 'audio', 'required': False, 'label': 'House rules screen guide audio', 'expected_key': 'house_rules_audio_m6_b2', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b3', 'block_order': 3, 'block_type': 'recap', 'label_en': 'Block 3: Recap', 'slots': [{'field': 'prompt_audio', 'order': 1, 'type': 'audio', 'required': True, 'label': 'Recap prompt audio', 'expected_key': 'prompt_audio_m6_b3', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m6_b3'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m6_b3', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b4', 'block_order': 4, 'block_type': 'story', 'label_en': 'Block 4: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m6_b4', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m6_b4'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m6_b4'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m6_b4', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b5', 'block_order': 5, 'block_type': 'story', 'label_en': 'Block 5: Story', 'slots': [{'field': 'video_file', 'order': 1, 'type': 'video', 'required': True, 'label': 'Story video', 'expected_key': 'video_file_m6_b5', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m6_b5'}, {'field': 'captions', 'order': 2, 'type': 'document', 'required': False, 'label': 'Subtitles (WebVTT)', 'expected_key': 'captions_m6_b5'}]}, {'field': 'prompts', 'order': 2, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m6_b5', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b6', 'block_order': 6, 'block_type': 'game', 'label_en': 'Block 6: Game', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b7', 'block_order': 7, 'block_type': 'reflect', 'label_en': 'Block 7: Reflect', 'slots': [{'field': 'prompts', 'order': 1, 'type': 'document', 'required': False, 'label': 'Discussion prompts (plain text, one prompt per line)', 'expected_key': 'prompts_m6_b7', 'children': []}]}, {'module_code': 'MIL06', 'block_id': 'm6-b8', 'block_order': 8, 'block_type': 'promise_close', 'label_en': 'Block 8: Promise Close', 'slots': [{'field': 'game_ref', 'order': 1, 'type': 'game_ref', 'required': True, 'label': 'Game deck (authored in game authoring)', 'expected_key': None, 'children': []}, {'field': 'endboard_audio', 'order': 2, 'type': 'audio', 'required': True, 'label': 'Closing endboard audio', 'expected_key': 'endboard_audio_m6_b8', 'children': [{'field': 'transcript', 'order': 1, 'type': 'document', 'required': False, 'label': 'Transcript', 'expected_key': 'transcript_m6_b8'}]}, {'field': 'jingle_audio', 'order': 3, 'type': 'audio', 'required': False, 'label': 'Closing jingle audio (plays on the jingle screen before the checklist)', 'expected_key': 'jingle_audio_m6_b8', 'children': []}]}]


# The deck each game-capable screen runs, per module. This used to live
# only in the tablet's bundled fixture manifest; it is editable data now
# (PATCH /admin/modules/{code}/screens/{block_id} with game_code), and
# these defaults mirror the shipped fixture so a converged environment
# serves the exact session the APK ran before the binding became
# admin-owned. A binding with no matching module_games row leaves the
# slot unbound (the tablet falls back to its fixture deck for that
# screen instead of failing the session).
SCREEN_GAME_BINDINGS: dict[tuple[str, str], str] = {
    ("MIL01", "m1-b4b"): "G01",
    ("MIL01", "m1-b6"): "G01",
    ("MIL01", "m1-b7"): "G05",
    ("MIL06", "m6-b6"): "G02",
}

for _row in SCREEN_SEED_ROWS:
    _bound = SCREEN_GAME_BINDINGS.get(
        (str(_row["module_code"]), str(_row["block_id"]))
    )
    if not _bound:
        continue
    for _slot in _row["slots"]:  # type: ignore[union-attr]
        if _slot.get("type") == "game_ref":
            _slot["game_code"] = _bound


def _template_label(label_en: str) -> str:
    """Strip the per-module 'Block N:' numbering; a template picker
    lists the screen KIND, not one module's numbering."""
    return re.sub(r"^Block \d+:\s*", "", label_en).strip()


def block_templates() -> list[dict[str, object]]:
    """The distinct block types a new screen can be created from, in
    canonical flow order, each carrying its template slot schema. The
    slots are deep copies (callers rewrite expected_key per block), and
    game_ref slots arrive unbound: the author picks the module's deck
    when the screen is created or later."""
    seen: dict[str, dict[str, object]] = {}
    for row in SCREEN_SEED_ROWS:
        block_type = str(row["block_type"])
        if block_type in seen:
            continue
        slots = copy.deepcopy(row["slots"])
        for slot in slots:  # type: ignore[union-attr]
            if slot.get("type") == "game_ref":
                slot.pop("game_code", None)
        seen[block_type] = {
            "block_type": block_type,
            "label_en": _template_label(str(row["label_en"])),
            "slots": slots,
        }
    return list(seen.values())


async def seed_module_screens(session: AsyncSession) -> None:
    """Insert the session-flow blocks missing by (module, block) and
    refresh the slot registry on rows that already exist (idempotent).

    Mirrors migrations 0011 + 0019 for environments whose schema is
    created straight from ORM metadata (tests, local dev): a row seeded
    before the prompts/guide-audio slots landed converges to the current
    registry, so the admin workspace and the screens endpoint show the
    same slots every environment shows.
    """
    from app.models import ModuleScreen

    existing = {
        (module_code, block_id)
        for module_code, block_id in (
            await session.execute(
                select(ModuleScreen.module_code, ModuleScreen.block_id)
            )
        ).all()
    }
    for r in SCREEN_SEED_ROWS:
        key = (str(r["module_code"]), str(r["block_id"]))
        if key not in existing:
            session.add(
                ModuleScreen(
                    module_code=key[0],
                    block_id=key[1],
                    block_order=int(r["block_order"]),
                    block_type=str(r["block_type"]),
                    label_en=str(r["label_en"]),
                    slots=r["slots"],
                )
            )
        else:
            await session.execute(
                sa_update(ModuleScreen)
                .where(
                    ModuleScreen.module_code == key[0],
                    ModuleScreen.block_id == key[1],
                )
                .values(slots=r["slots"])
            )
    await session.commit()
