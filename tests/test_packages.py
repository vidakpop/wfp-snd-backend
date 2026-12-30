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
from app.services.content_registry import seed_modules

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
