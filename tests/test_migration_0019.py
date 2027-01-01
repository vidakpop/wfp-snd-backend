"""Migration 0019 regression tests: the screen-slot transform must read
slots in BOTH wire shapes. PostgreSQL JSONB columns come back from the
driver as parsed lists; the original json.loads()-only path raised on
that shape and treated every row as slot-less, which rewrote story blocks
WITHOUT their video slots and recaps without prompt audio on the first
production run (repaired by 0020).
"""
import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "migration_0019",
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0019_screen_prompt_slots.py",
)
migration = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(migration)  # type: ignore[union-attr]

STORY_SLOTS = [
    {
        "field": "video_file",
        "order": 1,
        "type": "video",
        "required": True,
        "label": "Story video",
        "expected_key": "video_file_m1_b4",
        "children": [
            {
                "field": "transcript",
                "order": 1,
                "type": "document",
                "required": False,
                "label": "Transcript",
                "expected_key": "transcript_m1_b4",
                "children": [],
            }
        ],
    }
]


def test_jsonb_shape_list_keeps_original_slots() -> None:
    """The PostgreSQL driver's shape: slots arrive already parsed."""
    new_slots = migration._upgraded_slots("story", "m1-b4", STORY_SLOTS)
    fields = [s["field"] for s in new_slots]
    assert fields == ["video_file", "prompts"]
    video = new_slots[0]
    assert video["expected_key"] == "video_file_m1_b4"
    assert video["children"][0]["expected_key"] == "transcript_m1_b4"


def test_text_shape_json_string_keeps_original_slots() -> None:
    """The SQLite/TEXT shape: slots arrive as a JSON string."""
    new_slots = migration._upgraded_slots(
        "story", "m1-b4", json.loads(json.dumps(STORY_SLOTS))
    )
    assert [s["field"] for s in new_slots] == ["video_file", "prompts"]


def test_as_slots_accepts_both_shapes() -> None:
    assert migration._as_slots(STORY_SLOTS) == STORY_SLOTS
    assert migration._as_slots(json.dumps(STORY_SLOTS)) == STORY_SLOTS
    assert migration._as_slots(None) == []
    assert migration._as_slots("") == []
    assert migration._as_slots("not json") == []
    assert migration._as_slots({"not": "a list"}) == []


def test_recap_keeps_prompt_audio_and_gains_prompts() -> None:
    recap_slots = [
        {
            "field": "prompt_audio",
            "order": 1,
            "type": "audio",
            "required": True,
            "label": "Recap prompt audio",
            "expected_key": "prompt_audio_m2_b3",
            "children": [],
        }
    ]
    new_slots = migration._upgraded_slots("recap", "m2-b3", recap_slots)
    assert [s["field"] for s in new_slots] == ["prompt_audio", "prompts"]


def test_welcome_and_house_rules_gain_guide_audio() -> None:
    assert [
        s["field"]
        for s in migration._upgraded_slots("welcome", "m1-b1", [])
    ] == ["welcome_audio"]
    assert [
        s["field"]
        for s in migration._upgraded_slots("house_rules", "m1-b2", [])
    ] == ["house_rules_audio"]


def test_game_and_promise_close_unchanged() -> None:
    game_slots = [
        {"field": "game_ref", "order": 1, "type": "game_ref", "required": True,
         "label": "Game deck (authored in game authoring)", "expected_key": None,
         "children": []}
    ]
    assert migration._upgraded_slots("game", "m1-b6", game_slots) == game_slots


def test_idempotent_on_already_upgraded_rows() -> None:
    once = migration._upgraded_slots("story", "m1-b4", STORY_SLOTS)
    twice = migration._upgraded_slots("story", "m1-b4", once)
    assert twice == once
