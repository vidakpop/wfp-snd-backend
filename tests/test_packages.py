"""Package delivery (A09 tablet read side): publish freezes a manifest
snapshot (0012); GET /packages/latest serves it (device auth, profile-gated,
up_to_date short-circuit); GET /packages/assets/{id}/file streams the bytes;
the admin device-token mint is audited and produces a working device JWT.

Uses the shared conftest client (seeded TAB-SMB-C-004 FACILITATOR device);
asset storage is pointed at tmp_path so nothing touches the repo's var/.
"""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi import status
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import admin_content, packages
from app.core.config import Settings
from app.core.security import ROLE_ADMIN, create_admin_token
from app.services.content_registry import seed_module_games, seed_modules

pytestmark = pytest.mark.anyio

MP3_BYTES = b"ID3" + (b"\xff\xfb" + bytes(range(256))) * 64


def _admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


@pytest.fixture(autouse=True)
def _patch_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    storage = tmp_path / "assets"
    settings = Settings(asset_storage_dir=str(storage))
    monkeypatch.setattr(admin_content, "get_settings", lambda: settings)
    monkeypatch.setattr(packages, "get_settings", lambda: settings)
    return storage


@pytest.fixture(autouse=True)
async def _seeded_modules(session_maker: async_sessionmaker[AsyncSession]):
    async with session_maker() as s:
        await seed_modules(s)
        await seed_module_games(s)


async def _upload_asset(client: AsyncClient, key: str = "pkg_test_audio"):
    return await client.post(
        "/api/v1/admin/modules/MIL01/assets/upload",
        data={"asset_key": key, "language": "samburu"},
        files={"file": ("a.mp3", io.BytesIO(MP3_BYTES), "audio/mpeg")},
        headers=_admin_headers(),
    )


async def _publish(client: AsyncClient) -> dict:
    r = await client.patch(
        "/api/v1/admin/modules/MIL01",
        json={"status": "review", "publishable": True},
        headers=_admin_headers(),
    )
    assert r.status_code == status.HTTP_200_OK, r.text
    r = await client.post(
        "/api/v1/admin/modules/MIL01/publish", headers=_admin_headers()
    )
    assert r.status_code == status.HTTP_200_OK, r.text
    return r.json()


async def test_latest_serves_frozen_manifest_with_download_urls(
    client: AsyncClient, device_headers: dict[str, str]
):
    up = await _upload_asset(client)
    assert up.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED), up.text
    published = await _publish(client)

    r = await client.get("/api/v1/packages/latest?profile=FACILITATOR", headers=device_headers)
    assert r.status_code == status.HTTP_200_OK, r.text
    body = r.json()
    assert body["up_to_date"] is False
    assert body["package_version"] == published["package_version"]
    assert body["manifest"]["module_code"] == "MIL01"
    assert body["manifest_sha256"] == published["manifest_sha256"]
    assets = body["assets"]
    assert len(assets) == 1
    assert assets[0]["asset_key"] == "pkg_test_audio"
    assert assets[0]["download_url"].endswith(
        f"/api/v1/packages/assets/{assets[0]['id']}/file"
    )


async def test_latest_up_to_date_short_circuit(
    client: AsyncClient, device_headers: dict[str, str]
):
    await _upload_asset(client)
    published = await _publish(client)

    r = await client.get(
        f"/api/v1/packages/latest?profile=FACILITATOR&current={published['package_version']}",
        headers=device_headers,
    )
    assert r.status_code == status.HTTP_200_OK
    body = r.json()
    assert body["up_to_date"] is True
    # Nothing re-sent on the short-circuit: no manifest, no asset list.
    assert body["manifest"] is None
    assert body["assets"] == []


async def test_asset_file_streams_bytes_and_requires_device_auth(
    client: AsyncClient, device_headers: dict[str, str]
):
    await _upload_asset(client)
    await _publish(client)

    r = await client.get("/api/v1/packages/latest?profile=FACILITATOR", headers=device_headers)
    asset = r.json()["assets"][0]

    no_auth = await client.get(asset["download_url"])
    assert no_auth.status_code == status.HTTP_401_UNAUTHORIZED

    ok = await client.get(asset["download_url"], headers=device_headers)
    assert ok.status_code == status.HTTP_200_OK
    assert ok.content == MP3_BYTES
    assert ok.headers["content-type"].startswith("audio/")


async def test_profile_gate_and_unknown_profile(
    client: AsyncClient, device_headers: dict[str, str]
):
    await _upload_asset(client)
    await _publish(client)

    # FACILITATOR device asking for the HOUSEHOLD profile -> 403
    r = await client.get(
        "/api/v1/packages/latest?profile=HOUSEHOLD", headers=device_headers
    )
    assert r.status_code == status.HTTP_403_FORBIDDEN
    # Unknown profile -> 422
    r2 = await client.get(
        "/api/v1/packages/latest?profile=SPACESHIP", headers=device_headers
    )
    assert r2.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


async def test_no_published_package_is_404(
    client: AsyncClient, device_headers: dict[str, str]
):
    r = await client.get("/api/v1/packages/latest?profile=FACILITATOR", headers=device_headers)
    assert r.status_code == status.HTTP_404_NOT_FOUND


async def test_admin_token_mint_audited_and_working(client: AsyncClient):
    r = await client.post(
        "/api/v1/admin/devices/TAB-SMB-C-004/token", headers=_admin_headers()
    )
    assert r.status_code == status.HTTP_200_OK, r.text
    body = r.json()
    assert body["tablet_device_id"] == "TAB-SMB-C-004"
    assert body["device_profile"] == "FACILITATOR"
    assert body["device_token"].count(".") == 2  # a JWT

    # The minted token authenticates as the device on device-check.
    r2 = await client.post(
        "/api/v1/auth/device-check",
        headers={"Authorization": f"Bearer {body['device_token']}"},
    )
    assert r2.status_code == status.HTTP_200_OK
    assert r2.json()["tablet_device_id"] == "TAB-SMB-C-004"

    # The mint is in the audit log.
    r3 = await client.get(
        "/api/v1/admin/audit?limit=20", headers=_admin_headers()
    )
    actions = [row["action"] for row in r3.json()]
    assert "DEVICE_TOKEN_MINTED" in actions


async def test_publish_manifest_carries_contract_game_decks(
    client: AsyncClient, device_headers: dict[str, str]
) -> None:
    """The package manifest includes the module's authored decks mapped
    onto the tablet contract: seeded empty decks stay out (the contract
    needs cards), an authored G03 deck maps fully, and G05 skips the
    registry gate because the deck honours the invariants."""
    await _upload_asset(client)

    # MIL01 maps G01 + G05 from the seed, both with EMPTY decks: nothing
    # game-shaped reaches the package yet.
    published = await _publish(client)
    assert published["module_code"] == "MIL01"
    latest = (
        await client.get(
            "/api/v1/packages/latest?profile=FACILITATOR", headers=device_headers
        )
    ).json()
    assert latest["manifest"]["games"] == []

    # Author the G01 deck fully (flip cards with a reveal stack).
    games = (
        await client.get(
            "/api/v1/admin/modules/MIL01/games", headers=_admin_headers()
        )
    ).json()
    g01_id = next(g["id"] for g in games if g["game_code"] == "G01")
    r = await client.patch(
        f"/api/v1/admin/modules/MIL01/games/{g01_id}",
        headers=_admin_headers(),
        json={
            "deck": {
                "instruction_audio_asset_key": "g01_prompt",
                "mode": "flip_and_discover",
                "skip_allowed": True,
                "categories": [],
                "cards": [
                    {
                        "key": "card_family_vision",
                        "image_asset_key": "img_family_vision",
                        "question_audio_asset_key": "audio_vision_question",
                        "prompt_text_en": "What does a happy family look like?",
                        "answer_items_en": ["Everyone eats well", "Everyone helps"],
                    },
                    {
                        "key": "card_shared_meal",
                        "image_asset_key": "img_shared_meal",
                    },
                ],
            }
        },
    )
    assert r.status_code == status.HTTP_200_OK, r.text

    # Author the G05 deck with the invariants ON.
    g05_id = next(g["id"] for g in games if g["game_code"] == "G05")
    r = await client.patch(
        f"/api/v1/admin/modules/MIL01/games/{g05_id}",
        headers=_admin_headers(),
        json={
            "deck": {
                "mode": "promise",
                "skip_allowed": True,
                "aggregate_only": True,
                "categories": [],
                "cards": [
                    {
                        "key": "card_water",
                        "image_asset_key": "img_water",
                        "action_code": "ACT_WATER",
                    }
                ],
            }
        },
    )
    assert r.status_code == status.HTTP_200_OK, r.text

    published = await _publish(client)
    latest = (
        await client.get(
            "/api/v1/packages/latest?profile=FACILITATOR", headers=device_headers
        )
    ).json()
    games_out = latest["manifest"]["games"]
    assert len(games_out) == 2

    g01 = next(g for g in games_out if g["game_template"] == "G01")
    assert g01["deck_id"] == "MIL01_G01_v1.0.0"
    assert g01["module_id"] == "MIL01"
    assert g01["mode"] == "flip_and_discover"
    assert g01["cards"][0]["card_id"] == "card_family_vision"
    assert g01["cards"][0]["image_asset"] == "img_family_vision"
    assert g01["cards"][0]["question_audio"] == "audio_vision_question"
    assert g01["cards"][0]["answer_items_en"] == [
        "Everyone eats well",
        "Everyone helps",
    ]
    assert g01["cards"][1]["card_id"] == "card_shared_meal"
    assert g01["cards"][1]["order"] == 1

    g05 = next(g for g in games_out if g["game_template"] == "G05")
    assert g05["skip_allowed"] is True
    assert g05["aggregate_only"] is True
    assert g05["cards"][0]["action_code"] == "ACT_WATER"
