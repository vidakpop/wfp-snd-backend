"""Module screens, the session-flow screen map with live coverage.

The registry is seeded from the approved manifest structure (47 blocks
across the six MIL modules); coverage is computed against
module_assets, so an upload with the canonical key (<field>_<block_id>)
fills its slot the moment it lands. game_ref slots point at deck
authoring, not uploads.
"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.services.content_registry import (
    SCREEN_SEED_ROWS,
    seed_module_games,
    seed_module_screens,
    seed_modules,
)

ADMIN_API = "/api/v1/admin"


def _admin_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"}


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        await seed_modules(s)
        await seed_module_games(s)
        await seed_module_screens(s)


async def test_screen_map_lists_blocks_in_order(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers()
    )
    assert res.status_code == 200
    blocks = res.json()
    assert [b["block_order"] for b in blocks] == sorted(b["block_order"] for b in blocks)
    assert len(blocks) == 9
    assert blocks[0]["block_type"] == "welcome"
    # the learning content screen (design p13) sits between the montage
    # and the first discussion, carrying the deck reference
    learning = next(b for b in blocks if b["block_id"] == "m1-b4b")
    assert learning["block_type"] == "learning_content"
    assert learning["slots"][0]["field"] == "game_ref"
    # story block carries a video slot with the canonical key
    story = next(b for b in blocks if b["block_id"] == "m1-b4")
    slot = story["slots"][0]
    assert slot["field"] == "video_file"
    assert slot["expected_key"] == "video_file_m1_b4"
    assert slot["coverage"] == []


async def test_seed_matches_the_approved_structure(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """Every manifest block exists with the right order and type -
    content governance means the registry can never drift from the
    approved structure unnoticed."""
    await _seed(session_maker)
    res = await client.get(f"{ADMIN_API}/modules/MIL02/screens", headers=_admin_headers())
    blocks = res.json()
    seed = [r for r in SCREEN_SEED_ROWS if r["module_code"] == "MIL02"]
    assert len(blocks) == len(seed) == 8
    for got, want in zip(blocks, sorted(seed, key=lambda r: r["block_order"]), strict=True):
        assert got["block_id"] == want["block_id"]
        assert got["block_type"] == want["block_type"]
        assert got["block_order"] == want["block_order"]


async def test_coverage_fills_when_canonical_key_uploaded(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # Upload an asset with the canonical key for the MIL01 story slot.
    upsert = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json={
            "asset_key": "video_file_m1_b4",
            "asset_type": "video",
            "language": "samburu",
            "file_uri": "s3://test/m1b4.mp4",
            "sha256": "c" * 64,
            "size_bytes": 5000,
        },
    )
    assert upsert.status_code in (200, 201)

    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers()
    )
    story = next(b for b in res.json() if b["block_id"] == "m1-b4")
    slot = story["slots"][0]
    assert len(slot["coverage"]) == 1
    assert slot["coverage"][0]["language"] == "samburu"
    assert slot["coverage"][0]["asset_key"] == "video_file_m1_b4"

    # A second language fills the same slot twice.
    await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json={
            "asset_key": "video_file_m1_b4",
            "asset_type": "video",
            "language": "sw",
            "file_uri": "s3://test/m1b4-sw.mp4",
            "sha256": "d" * 64,
            "size_bytes": 5000,
        },
    )
    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers()
    )
    slot = next(
        b for b in res.json() if b["block_id"] == "m1-b4"
    )["slots"][0]
    assert {c["language"] for c in slot["coverage"]} == {"samburu", "sw"}

    # Cleanup: remove both uploads so the slot is honest again.
    listing = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    ids = [a["id"] for a in listing.json() if a["asset_key"] == "video_file_m1_b4"]
    for asset_id in ids:
        await client.delete(
            f"{ADMIN_API}/modules/MIL01/assets/{asset_id}", headers=_admin_headers()
        )


async def test_game_ref_slots_never_take_uploads(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers()
    )
    close = next(b for b in res.json() if b["block_id"] == "m1-b7")
    game_slot = next(s for s in close["slots"] if s["field"] == "game_ref")
    assert game_slot["expected_key"] is None
    assert game_slot["coverage"] == []


async def test_screens_readonly_can_read(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.get(f"{ADMIN_API}/modules/MIL01/screens", headers=_me_headers())
    assert res.status_code == 200
    assert len(res.json()) == 9

async def test_transcript_child_fills_with_its_own_key(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """LMS-style linkage: the transcript is a CHILD of the video slot
    with its own canonical key (transcript_<block>), uploading it
    fills the child, not the parent video."""
    await _seed(session_maker)
    upsert = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets",
        headers=_admin_headers(),
        json={
            "asset_key": "transcript_m1_b4",
            "asset_type": "document",
            "language": "samburu",
            "file_uri": "s3://test/m1b4-transcript.pdf",
            "sha256": "e" * 64,
            "size_bytes": 900,
        },
    )
    assert upsert.status_code in (200, 201)

    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers()
    )
    story = next(b for b in res.json() if b["block_id"] == "m1-b4")
    video_slot = story["slots"][0]
    # parent still uncovered
    assert video_slot["coverage"] == []
    # child transcript covered, captions still empty
    transcript = next(c for c in video_slot["children"] if c["field"] == "transcript")
    captions = next(c for c in video_slot["children"] if c["field"] == "captions")
    assert len(transcript["coverage"]) == 1
    assert transcript["coverage"][0]["asset_key"] == "transcript_m1_b4"
    assert captions["coverage"] == []

    # cleanup
    listing = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    ids = [a["id"] for a in listing.json() if a["asset_key"] == "transcript_m1_b4"]
    for asset_id in ids:
        await client.delete(
            f"{ADMIN_API}/modules/MIL01/assets/{asset_id}", headers=_admin_headers()
        )
