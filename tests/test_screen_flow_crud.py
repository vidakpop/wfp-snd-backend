"""Screen flow composition: the admin owns which screens a module has,
in which order, each game screen bound to one of the module's decks.

Templates freeze the slot SCHEMA per block kind; composition is data.
Publish freezes the composed flow into the package manifest (blocks[]
with game_ref), so a published package stays reproducible and flow
edits land with the NEXT publish.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import admin_content, packages
from app.core.config import Settings
from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import ContentPackage
from app.services.content_registry import (
    block_templates,
    seed_module_games,
    seed_module_screens,
    seed_modules,
)

pytestmark = pytest.mark.anyio

ADMIN_API = "/api/v1/admin"
MP3_BYTES = b"ID3" + (b"\xff\xfb" + bytes(range(256))) * 64


def _admin_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"}


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


@pytest.fixture(autouse=True)
def _patch_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    storage = tmp_path / "assets"
    settings = Settings(asset_storage_dir=str(storage))
    monkeypatch.setattr(admin_content, "get_settings", lambda: settings)
    monkeypatch.setattr(packages, "get_settings", lambda: settings)
    return storage


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        await seed_modules(s)
        await seed_module_games(s)
        await seed_module_screens(s)


async def _upload(
    client: AsyncClient, module: str, key: str
) -> None:
    r = await client.post(
        f"{ADMIN_API}/modules/{module}/assets/upload",
        data={"asset_key": key, "language": "samburu"},
        files={"file": ("a.mp3", io.BytesIO(MP3_BYTES), "audio/mpeg")},
        headers=_admin_headers(),
    )
    assert r.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED), r.text


async def _publish(client: AsyncClient, module: str) -> dict:
    r = await client.patch(
        f"{ADMIN_API}/modules/{module}",
        json={"status": "review", "publishable": True},
        headers=_admin_headers(),
    )
    assert r.status_code == status.HTTP_200_OK, r.text
    r = await client.post(
        f"{ADMIN_API}/modules/{module}/publish", headers=_admin_headers()
    )
    assert r.status_code == status.HTTP_200_OK, r.text
    return r.json()


# ------------------------------------------------------------ templates ----


async def test_templates_list_the_screen_kinds_without_module_numbering(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/screen-templates", headers=_me_headers()
    )
    assert res.status_code == status.HTTP_200_OK
    templates = res.json()
    assert [t["block_type"] for t in templates] == [
        str(t["block_type"]) for t in block_templates()
    ]
    welcome = next(t for t in templates if t["block_type"] == "welcome")
    assert welcome["label_en"] == "Welcome"  # no "Block 1:" prefix
    game = next(t for t in templates if t["block_type"] == "game")
    assert game["slots"][0]["type"] == "game_ref"
    # templates arrive unbound: the author picks the module's deck
    assert game["slots"][0]["game_code"] is None
    assert all(t["slots"][0]["coverage"] == [] for t in templates)


# --------------------------------------------------------------- create ----


async def test_create_appends_a_screen_with_rewritten_keys(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/screens",
        json={"block_type": "recap"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text
    screen = res.json()
    # next free numeric tail after m1-b1..b7 (b4b/b5b carry letters)
    assert screen["block_id"] == "m1-b8"
    assert screen["block_order"] == 10  # appended after the 9 seeded
    assert screen["label_en"] == "Recap"
    slot = screen["slots"][0]
    assert slot["field"] == "prompt_audio"
    assert slot["expected_key"] == "prompt_audio_m1_b8"
    assert slot["coverage"] == []
    # prompts slot follows with its own rewritten key
    assert screen["slots"][1]["expected_key"] == "prompts_m1_b8"

    # the map carries the new screen in order, orders contiguous
    res = await client.get(f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers())
    orders = [b["block_order"] for b in res.json()]
    assert orders == list(range(1, 11))


async def test_create_inserts_at_position_and_shifts_orders(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/screens",
        json={"block_type": "reflect", "position": 2, "label_en": "Pause and reflect"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text
    assert res.json()["block_order"] == 2
    res = await client.get(f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers())
    blocks = res.json()
    assert blocks[1]["block_id"] == "m1-b8"
    assert [b["block_order"] for b in blocks] == list(range(1, 11))
    # the seeded house-rules screen shifted down, order stays its own
    assert blocks[2]["block_id"] == "m1-b2"


async def test_create_rejects_unknown_type_and_write_role(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/screens",
        json={"block_type": "hologram"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "unknown screen type" in res.json()["detail"]
    # read-only role cannot compose the flow
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/screens",
        json={"block_type": "recap"},
        headers=_me_headers(),
    )
    assert res.status_code == status.HTTP_403_FORBIDDEN


# ---------------------------------------------------------------- patch ----


async def test_patch_renames_moves_and_binds_a_deck(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # bind the promise screen to the module's G05 deck
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b7",
        json={"game_code": "G05"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    slot = res.json()["slots"][0]
    assert slot["type"] == "game_ref"
    assert slot["game_code"] == "G05"

    # move it up one slot, orders renormalize with no gaps
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b7",
        json={"position": 8},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_200_OK
    assert res.json()["block_order"] == 8
    res = await client.get(f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers())
    assert [b["block_order"] for b in res.json()] == list(range(1, 10))

    # rename
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b7",
        json={"label_en": "Promise and close"},
        headers=_admin_headers(),
    )
    assert res.json()["label_en"] == "Promise and close"

    # explicit null clears the binding
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b7",
        json={"game_code": None},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_200_OK
    assert res.json()["slots"][0]["game_code"] is None


async def test_patch_game_binding_validates_the_module_and_block(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # not a mapped game
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b6",
        json={"game_code": "G03"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "not mapped to module" in res.json()["detail"]
    # block without a deck slot
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b3",
        json={"game_code": "G01"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "runs no deck" in res.json()["detail"]
    # empty patch is an honest 422
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b3",
        json={},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    # unknown screen
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b99",
        json={"label_en": "Ghost"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_404_NOT_FOUND


# --------------------------------------------------------------- delete ----


async def test_delete_reports_orphans_and_keeps_at_least_one_screen(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # an upload lands against the block's own canonical key
    await _upload(client, "MIL01", "prompts_m1_b3")
    res = await client.delete(
        f"{ADMIN_API}/modules/MIL01/screens/m1-b3", headers=_admin_headers()
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    body = res.json()
    assert body["block_id"] == "m1-b3"
    assert body["orphaned_asset_keys"] == ["prompts_m1_b3"]

    # the asset survived: the registry still holds the upload (it is
    # an orphan now, the coverage view shows it without a screen)
    res = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    keys = [a["asset_key"] for a in res.json()]
    assert "prompts_m1_b3" in keys

    # deleting the LAST remaining screen is refused
    while True:
        res = await client.get(f"{ADMIN_API}/modules/MIL01/screens", headers=_admin_headers())
        blocks = res.json()
        if len(blocks) == 1:
            r = await client.delete(
                f"{ADMIN_API}/modules/MIL01/screens/{blocks[0]['block_id']}",
                headers=_admin_headers(),
            )
            assert r.status_code == status.HTTP_409_CONFLICT
            break
        r = await client.delete(
            f"{ADMIN_API}/modules/MIL01/screens/{blocks[0]['block_id']}",
            headers=_admin_headers(),
        )
        assert r.status_code == status.HTTP_200_OK, r.text


# -------------------------------------------------------------- publish ----


async def test_publish_freezes_the_composed_flow_into_the_manifest(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # The course-map card row is authoring surface for the module cover,
    # not a session screen: it must never ship in the flow (the tablet
    # contract has no module_card type and rejects the whole flow).
    from app.models import ModuleScreen

    async with session_maker() as s:
        existing = (
            await s.scalars(
                select(ModuleScreen.id).where(
                    ModuleScreen.module_code == "MIL01"
                )
            )
        ).all()
        if existing:
            s.add(
                ModuleScreen(
                    module_code="MIL01",
                    block_id="card",
                    block_order=0,
                    block_type="module_card",
                    label_en="Course map card",
                    slots=[],
                )
            )
            await s.commit()
    await _upload(client, "MIL01", "pkg_flow_audio")
    published = await _publish(client, "MIL01")

    import json as _json

    async with session_maker() as s:
        package = (
            await s.scalars(
                select(ContentPackage).where(
                    ContentPackage.package_version == published["package_version"]
                )
            )
        ).first()
        assert package is not None
        manifest = _json.loads(package.manifest_json)
    blocks = manifest["blocks"]
    assert [b["block_id"] for b in blocks] == [
        "m1-b1", "m1-b2", "m1-b3", "m1-b4", "m1-b4b",
        "m1-b5", "m1-b5b", "m1-b6", "m1-b7",
    ]
    by_id = {b["block_id"]: b for b in blocks}
    assert by_id["m1-b1"]["type"] == "welcome"
    assert by_id["m1-b4"]["order"] == 4
    # game screens carry their deck as the tablet's parseGameRef shape
    assert by_id["m1-b4b"]["game_ref"] == "MIL01-G01"
    assert by_id["m1-b6"]["game_ref"] == "MIL01-G01"
    assert by_id["m1-b7"]["game_ref"] == "MIL01-G05"
    # non-game screens ship without a game_ref key at all
    assert "game_ref" not in by_id["m1-b3"]


async def test_publish_carries_flow_edits_from_draft_screens(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """A screen composed after the seeds ships in the NEXT publish with
    its rewritten keys and its chosen deck."""
    await _seed(session_maker)
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/screens",
        json={"block_type": "game", "label_en": "Bonus round"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_201_CREATED, res.text
    new_id = res.json()["block_id"]
    res = await client.patch(
        f"{ADMIN_API}/modules/MIL01/screens/{new_id}",
        json={"game_code": "G01"},
        headers=_admin_headers(),
    )
    assert res.status_code == status.HTTP_200_OK

    await _upload(client, "MIL01", "pkg_flow_audio2")
    published = await _publish(client, "MIL01")

    import json as _json

    async with session_maker() as s:
        package = (
            await s.scalars(
                select(ContentPackage).where(
                    ContentPackage.package_version == published["package_version"]
                )
            )
        ).first()
        manifest = _json.loads(package.manifest_json)
    added = next(b for b in manifest["blocks"] if b["block_id"] == new_id)
    assert added["type"] == "game"
    assert added["label_en"] == "Bonus round"
    assert added["order"] == 10
    assert added["game_ref"] == "MIL01-G01"


async def test_asset_delete_names_the_stale_published_package(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """Deleting an asset the served package still references is ALLOWED
    (the registry is live truth; republish snapshots it), but the
    response names the package that went stale so the admin knows to
    republish - a new device sync would 409 until they do."""
    import json as _json

    from sqlalchemy import select as _select

    from app.models import ContentPackage

    await _seed(session_maker)
    await _upload(client, "MIL01", "pkg_stale_audio")
    published = await _publish(client, "MIL01")

    async with session_maker() as s:
        package = (
            await s.scalars(
                _select(ContentPackage).where(
                    ContentPackage.package_version == published["package_version"]
                )
            )
        ).first()
        manifest = _json.loads(package.manifest_json)
        next(
            a for a in manifest["assets"] if a["asset_key"] == "pkg_stale_audio"
        )
    res = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    asset_id = next(
        a["id"] for a in res.json() if a["asset_key"] == "pkg_stale_audio"
    )
    res = await client.delete(
        f"{ADMIN_API}/modules/MIL01/assets/{asset_id}", headers=_admin_headers()
    )
    assert res.status_code == status.HTTP_200_OK, res.text
    body = res.json()
    assert body["status"] == "ok"
    assert body["stale_published_package"] == published["package_version"]

    # an asset the package does NOT reference deletes without the warning
    await _upload(client, "MIL01", "pkg_unpublished_audio")
    res = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    asset_id = next(
        a["id"] for a in res.json() if a["asset_key"] == "pkg_unpublished_audio"
    )
    res = await client.delete(
        f"{ADMIN_API}/modules/MIL01/assets/{asset_id}", headers=_admin_headers()
    )
    assert res.status_code == status.HTTP_200_OK
    assert res.json()["stale_published_package"] is None
