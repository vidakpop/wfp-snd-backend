# ruff: noqa: E501
"""Repair the screen-slot registry: re-sync every row to canonical.

0019 read module_screens.slots with json.loads(), but the column is
JSONB on PostgreSQL: the driver hands back a parsed LIST, the loads()
call raised, and the except-path treated every row as slot-less. Rows
whose block type gained a field were rewritten with ONLY the new field,
so all 10 story blocks lost video_file (and transcript/captions) and
all 5 recap blocks lost prompt_audio (and transcript) on environments
that ran the broken 0019. Blocks whose transform produced no change
(game, promise_close, module_card) were skipped and kept their slots.

0020 re-writes every row's slots from the canonical registry (the same
shape 0011/0017/0019 seed for fresh environments: 47 session blocks +
the per-module course-map card), which repairs the damaged rows and
converges any drift. The transform in 0019 is fixed too, so fresh
replays never hit the bug.

Revision ID: 0020
Revises: 0019
"""
from __future__ import annotations

import json

import sqlalchemy as sa

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

CANONICAL_SCREENS = [
    ('MIL01', 'card', 0, 'module_card', 'Course map card',
     json.loads('[{"field": "cover_image", "order": 1, "type": "image", "required": true, "label": "Card cover image", "expected_key": "module_cover", "children": []}, {"field": "title_audio", "order": 2, "type": "audio", "required": true, "label": "Module title audio (the course-map guide voice)", "expected_key": "module_title_audio", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "module_title_transcript", "children": []}]}]'),
     ),
    ('MIL01', 'm1-b1', 1, 'welcome', 'Block 1: Welcome',
     json.loads('[{"field": "welcome_audio", "order": 1, "type": "audio", "required": false, "label": "Welcome screen guide audio", "expected_key": "welcome_audio_m1_b1", "children": []}]'),
     ),
    ('MIL01', 'm1-b2', 2, 'house_rules', 'Block 2: House Rules',
     json.loads('[{"field": "house_rules_audio", "order": 1, "type": "audio", "required": false, "label": "House rules screen guide audio", "expected_key": "house_rules_audio_m1_b2", "children": []}]'),
     ),
    ('MIL01', 'm1-b3', 3, 'icebreaker', 'Block 3: Icebreaker',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m1_b3", "children": []}]'),
     ),
    ('MIL01', 'm1-b4', 4, 'story', 'Block 4: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m1_b4", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m1_b4"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m1_b4"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m1_b4", "children": []}]'),
     ),
    ('MIL01', 'm1-b5', 5, 'discuss', 'Block 5: Discuss',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m1_b5", "children": []}]'),
     ),
    ('MIL01', 'm1-b5b', 6, 'discuss', 'Block 6: Discuss',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m1_b5b", "children": []}]'),
     ),
    ('MIL01', 'm1-b6', 7, 'game', 'Block 7: Game',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}]'),
     ),
    ('MIL01', 'm1-b7', 8, 'promise_close', 'Block 8: Promise Close',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}, {"field": "endboard_audio", "order": 2, "type": "audio", "required": true, "label": "Closing endboard audio", "expected_key": "endboard_audio_m1_b7", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m1_b7"}]}]'),
     ),
    ('MIL02', 'card', 0, 'module_card', 'Course map card',
     json.loads('[{"field": "cover_image", "order": 1, "type": "image", "required": true, "label": "Card cover image", "expected_key": "module_cover", "children": []}, {"field": "title_audio", "order": 2, "type": "audio", "required": true, "label": "Module title audio (the course-map guide voice)", "expected_key": "module_title_audio", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "module_title_transcript", "children": []}]}]'),
     ),
    ('MIL02', 'm2-b1', 1, 'welcome', 'Block 1: Welcome',
     json.loads('[{"field": "welcome_audio", "order": 1, "type": "audio", "required": false, "label": "Welcome screen guide audio", "expected_key": "welcome_audio_m2_b1", "children": []}]'),
     ),
    ('MIL02', 'm2-b2', 2, 'house_rules', 'Block 2: House Rules',
     json.loads('[{"field": "house_rules_audio", "order": 1, "type": "audio", "required": false, "label": "House rules screen guide audio", "expected_key": "house_rules_audio_m2_b2", "children": []}]'),
     ),
    ('MIL02', 'm2-b3', 3, 'recap', 'Block 3: Recap',
     json.loads('[{"field": "prompt_audio", "order": 1, "type": "audio", "required": true, "label": "Recap prompt audio", "expected_key": "prompt_audio_m2_b3", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m2_b3"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m2_b3", "children": []}]'),
     ),
    ('MIL02', 'm2-b4', 4, 'story', 'Block 4: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m2_b4", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m2_b4"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m2_b4"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m2_b4", "children": []}]'),
     ),
    ('MIL02', 'm2-b5', 5, 'game', 'Block 5: Game',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}]'),
     ),
    ('MIL02', 'm2-b6', 6, 'story', 'Block 6: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m2_b6", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m2_b6"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m2_b6"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m2_b6", "children": []}]'),
     ),
    ('MIL02', 'm2-b7', 7, 'reflect', 'Block 7: Reflect',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m2_b7", "children": []}]'),
     ),
    ('MIL02', 'm2-b8', 8, 'promise_close', 'Block 8: Promise Close',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}, {"field": "endboard_audio", "order": 2, "type": "audio", "required": true, "label": "Closing endboard audio", "expected_key": "endboard_audio_m2_b8", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m2_b8"}]}]'),
     ),
    ('MIL03', 'card', 0, 'module_card', 'Course map card',
     json.loads('[{"field": "cover_image", "order": 1, "type": "image", "required": true, "label": "Card cover image", "expected_key": "module_cover", "children": []}, {"field": "title_audio", "order": 2, "type": "audio", "required": true, "label": "Module title audio (the course-map guide voice)", "expected_key": "module_title_audio", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "module_title_transcript", "children": []}]}]'),
     ),
    ('MIL03', 'm3-b1', 1, 'welcome', 'Block 1: Welcome',
     json.loads('[{"field": "welcome_audio", "order": 1, "type": "audio", "required": false, "label": "Welcome screen guide audio", "expected_key": "welcome_audio_m3_b1", "children": []}]'),
     ),
    ('MIL03', 'm3-b2', 2, 'house_rules', 'Block 2: House Rules',
     json.loads('[{"field": "house_rules_audio", "order": 1, "type": "audio", "required": false, "label": "House rules screen guide audio", "expected_key": "house_rules_audio_m3_b2", "children": []}]'),
     ),
    ('MIL03', 'm3-b3', 3, 'recap', 'Block 3: Recap',
     json.loads('[{"field": "prompt_audio", "order": 1, "type": "audio", "required": true, "label": "Recap prompt audio", "expected_key": "prompt_audio_m3_b3", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m3_b3"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m3_b3", "children": []}]'),
     ),
    ('MIL03', 'm3-b4', 4, 'story', 'Block 4: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m3_b4", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m3_b4"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m3_b4"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m3_b4", "children": []}]'),
     ),
    ('MIL03', 'm3-b5', 5, 'game', 'Block 5: Game',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}]'),
     ),
    ('MIL03', 'm3-b6', 6, 'reflect', 'Block 6: Reflect',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m3_b6", "children": []}]'),
     ),
    ('MIL03', 'm3-b7', 7, 'promise_close', 'Block 7: Promise Close',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}, {"field": "endboard_audio", "order": 2, "type": "audio", "required": true, "label": "Closing endboard audio", "expected_key": "endboard_audio_m3_b7", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m3_b7"}]}]'),
     ),
    ('MIL04', 'card', 0, 'module_card', 'Course map card',
     json.loads('[{"field": "cover_image", "order": 1, "type": "image", "required": true, "label": "Card cover image", "expected_key": "module_cover", "children": []}, {"field": "title_audio", "order": 2, "type": "audio", "required": true, "label": "Module title audio (the course-map guide voice)", "expected_key": "module_title_audio", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "module_title_transcript", "children": []}]}]'),
     ),
    ('MIL04', 'm4-b1', 1, 'welcome', 'Block 1: Welcome',
     json.loads('[{"field": "welcome_audio", "order": 1, "type": "audio", "required": false, "label": "Welcome screen guide audio", "expected_key": "welcome_audio_m4_b1", "children": []}]'),
     ),
    ('MIL04', 'm4-b2', 2, 'house_rules', 'Block 2: House Rules',
     json.loads('[{"field": "house_rules_audio", "order": 1, "type": "audio", "required": false, "label": "House rules screen guide audio", "expected_key": "house_rules_audio_m4_b2", "children": []}]'),
     ),
    ('MIL04', 'm4-b3', 3, 'recap', 'Block 3: Recap',
     json.loads('[{"field": "prompt_audio", "order": 1, "type": "audio", "required": true, "label": "Recap prompt audio", "expected_key": "prompt_audio_m4_b3", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m4_b3"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m4_b3", "children": []}]'),
     ),
    ('MIL04', 'm4-b4', 4, 'story', 'Block 4: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m4_b4", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m4_b4"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m4_b4"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m4_b4", "children": []}]'),
     ),
    ('MIL04', 'm4-b5', 5, 'story', 'Block 5: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m4_b5", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m4_b5"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m4_b5"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m4_b5", "children": []}]'),
     ),
    ('MIL04', 'm4-b6', 6, 'game', 'Block 6: Game',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}]'),
     ),
    ('MIL04', 'm4-b7', 7, 'reflect', 'Block 7: Reflect',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m4_b7", "children": []}]'),
     ),
    ('MIL04', 'm4-b8', 8, 'promise_close', 'Block 8: Promise Close',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}, {"field": "endboard_audio", "order": 2, "type": "audio", "required": true, "label": "Closing endboard audio", "expected_key": "endboard_audio_m4_b8", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m4_b8"}]}]'),
     ),
    ('MIL05', 'card', 0, 'module_card', 'Course map card',
     json.loads('[{"field": "cover_image", "order": 1, "type": "image", "required": true, "label": "Card cover image", "expected_key": "module_cover", "children": []}, {"field": "title_audio", "order": 2, "type": "audio", "required": true, "label": "Module title audio (the course-map guide voice)", "expected_key": "module_title_audio", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "module_title_transcript", "children": []}]}]'),
     ),
    ('MIL05', 'm5-b1', 1, 'welcome', 'Block 1: Welcome',
     json.loads('[{"field": "welcome_audio", "order": 1, "type": "audio", "required": false, "label": "Welcome screen guide audio", "expected_key": "welcome_audio_m5_b1", "children": []}]'),
     ),
    ('MIL05', 'm5-b2', 2, 'house_rules', 'Block 2: House Rules',
     json.loads('[{"field": "house_rules_audio", "order": 1, "type": "audio", "required": false, "label": "House rules screen guide audio", "expected_key": "house_rules_audio_m5_b2", "children": []}]'),
     ),
    ('MIL05', 'm5-b3', 3, 'recap', 'Block 3: Recap',
     json.loads('[{"field": "prompt_audio", "order": 1, "type": "audio", "required": true, "label": "Recap prompt audio", "expected_key": "prompt_audio_m5_b3", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m5_b3"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m5_b3", "children": []}]'),
     ),
    ('MIL05', 'm5-b4', 4, 'story', 'Block 4: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m5_b4", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m5_b4"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m5_b4"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m5_b4", "children": []}]'),
     ),
    ('MIL05', 'm5-b5', 6, 'game', 'Block 6: Game',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}]'),
     ),
    ('MIL05', 'm5-b6', 5, 'story', 'Block 5: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m5_b6", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m5_b6"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m5_b6"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m5_b6", "children": []}]'),
     ),
    ('MIL05', 'm5-b7', 7, 'reflect', 'Block 7: Reflect',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m5_b7", "children": []}]'),
     ),
    ('MIL05', 'm5-b8', 8, 'promise_close', 'Block 8: Promise Close',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}, {"field": "endboard_audio", "order": 2, "type": "audio", "required": true, "label": "Closing endboard audio", "expected_key": "endboard_audio_m5_b8", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m5_b8"}]}]'),
     ),
    ('MIL06', 'card', 0, 'module_card', 'Course map card',
     json.loads('[{"field": "cover_image", "order": 1, "type": "image", "required": true, "label": "Card cover image", "expected_key": "module_cover", "children": []}, {"field": "title_audio", "order": 2, "type": "audio", "required": true, "label": "Module title audio (the course-map guide voice)", "expected_key": "module_title_audio", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "module_title_transcript", "children": []}]}]'),
     ),
    ('MIL06', 'm6-b1', 1, 'welcome', 'Block 1: Welcome',
     json.loads('[{"field": "welcome_audio", "order": 1, "type": "audio", "required": false, "label": "Welcome screen guide audio", "expected_key": "welcome_audio_m6_b1", "children": []}]'),
     ),
    ('MIL06', 'm6-b2', 2, 'house_rules', 'Block 2: House Rules',
     json.loads('[{"field": "house_rules_audio", "order": 1, "type": "audio", "required": false, "label": "House rules screen guide audio", "expected_key": "house_rules_audio_m6_b2", "children": []}]'),
     ),
    ('MIL06', 'm6-b3', 3, 'recap', 'Block 3: Recap',
     json.loads('[{"field": "prompt_audio", "order": 1, "type": "audio", "required": true, "label": "Recap prompt audio", "expected_key": "prompt_audio_m6_b3", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m6_b3"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m6_b3", "children": []}]'),
     ),
    ('MIL06', 'm6-b4', 4, 'story', 'Block 4: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m6_b4", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m6_b4"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m6_b4"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m6_b4", "children": []}]'),
     ),
    ('MIL06', 'm6-b5', 5, 'story', 'Block 5: Story',
     json.loads('[{"field": "video_file", "order": 1, "type": "video", "required": true, "label": "Story video", "expected_key": "video_file_m6_b5", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m6_b5"}, {"field": "captions", "order": 2, "type": "document", "required": false, "label": "Subtitles (WebVTT)", "expected_key": "captions_m6_b5"}]}, {"field": "prompts", "order": 2, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m6_b5", "children": []}]'),
     ),
    ('MIL06', 'm6-b6', 6, 'game', 'Block 6: Game',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}]'),
     ),
    ('MIL06', 'm6-b7', 7, 'reflect', 'Block 7: Reflect',
     json.loads('[{"field": "prompts", "order": 1, "type": "document", "required": false, "label": "Discussion prompts (plain text, one prompt per line)", "expected_key": "prompts_m6_b7", "children": []}]'),
     ),
    ('MIL06', 'm6-b8', 8, 'promise_close', 'Block 8: Promise Close',
     json.loads('[{"field": "game_ref", "order": 1, "type": "game_ref", "required": true, "label": "Game deck (authored in game authoring)", "expected_key": null, "children": []}, {"field": "endboard_audio", "order": 2, "type": "audio", "required": true, "label": "Closing endboard audio", "expected_key": "endboard_audio_m6_b8", "children": [{"field": "transcript", "order": 1, "type": "document", "required": false, "label": "Transcript", "expected_key": "transcript_m6_b8"}]}]'),
     ),
]



def upgrade() -> None:
    for module_code, block_id, _order, _btype, _label, slots in CANONICAL_SCREENS:
        op.get_bind().execute(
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
    """No-op: the pre-0020 state is the damaged registry 0019 produced on
    PostgreSQL; restoring it would re-lose story video and recap audio
    slots. The canonical shape is the honest baseline."""
