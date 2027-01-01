"""Modules publish independently: changing, breaking or retiring one leaves
every other module's package exactly as it was."""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import admin_content, packages
from app.core.config import Settings
from app.core.security import ROLE_ADMIN, create_admin_token
from app.models import ContentPackage
from app.services.content_registry import seed_module_games, seed_modules

pytestmark = pytest.mark.anyio

ADMIN = "/api/v1/admin/modules"
MODULES = "/api/v1/packages/modules?profile=FACILITATOR"
LATEST = "/api/v1/packages/latest?profile=FACILITATOR"


def _admin() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"}


@pytest.fixture(autouse=True)
def _patch_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = Settings(asset_storage_dir=str(tmp_path / "assets"))
    monkeypatch.setattr(admin_content, "get_settings", lambda: settings)
    monkeypatch.setattr(packages, "get_settings", lambda: settings)


@pytest.fixture(autouse=True)
async def _seeded(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        await seed_modules(s)
        await seed_module_games(s)


async def _publish(client: AsyncClient, code: str) -> str:
    """Upload one recording, publish, and return the package version."""
    up = await client.post(
        f"{ADMIN}/{code}/assets/upload",
        data={"asset_key": "test_audio", "language": "samburu"},
        files={"file": ("a.mp3", io.BytesIO(b"ID3" + code.encode()), "audio/mpeg")},
        headers=_admin(),
    )
    assert up.status_code in (200, 201), up.text
    r = await client.patch(
        f"{ADMIN}/{code}", json={"status": "review", "publishable": True}, headers=_admin()
    )
    assert r.status_code == 200, r.text
    r = await client.post(f"{ADMIN}/{code}/publish", headers=_admin())
    assert r.status_code == 200, r.text
    return str(r.json()["package_version"])


async def _versions(client: AsyncClient, headers: dict[str, str]) -> dict[str, str]:
    r = await client.get(MODULES, headers=headers)
    assert r.status_code == 200, r.text
    return {m["module_code"]: m["package_version"] for m in r.json()["modules"]}


async def test_publishing_one_module_keeps_the_others(
    client: AsyncClient, device_headers: dict[str, str]
) -> None:
    assert await _versions(client, device_headers) == {}
    mil01 = await _publish(client, "MIL01")
    mil02 = await _publish(client, "MIL02")
    husb01 = await _publish(client, "HUSB01")
    await _publish(client, "PBW01")  # household content, never on this tablet
    assert await _versions(client, device_headers) == {
        "MIL01": mil01,
        "MIL02": mil02,
        "HUSB01": husb01,
    }

    r = await client.get(f"{LATEST}&module=MIL01", headers=device_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["package_version"] == mil01
    assert body["manifest"]["module_code"] == "MIL01"
    file = await client.get(body["assets"][0]["download_url"], headers=device_headers)
    assert file.content == b"ID3MIL01"

    same = await client.get(f"{LATEST}&module=MIL01&current={mil01}", headers=device_headers)
    assert same.json()["up_to_date"] is True


async def test_newest_package_of_each_module_is_served(
    client: AsyncClient,
    device_headers: dict[str, str],
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    mil01 = await _publish(client, "MIL01")
    async with session_maker() as s:
        row = await s.get(ContentPackage, mil01)
        assert row is not None
        for version, year, manifest in (
            ("MIL-MIL01-v20200101T000000Z", 2020, row.manifest_json),
            ("MIL-MIL01-v20990101T000000Z", 2099, "{}"),  # predates snapshots
        ):
            s.add(
                ContentPackage(
                    package_version=version,
                    audience_track="MIL",
                    manifest_sha256="a" * 64,
                    manifest_json=manifest,
                    approval_status="published",
                    publishable=True,
                    created_at_utc=row.created_at_utc.replace(year=year, day=1),
                )
            )
        await s.commit()
    assert await _versions(client, device_headers) == {"MIL01": mil01}


async def test_review_keeps_serving_and_retire_withdraws_only_that_module(
    client: AsyncClient, device_headers: dict[str, str]
) -> None:
    mil01 = await _publish(client, "MIL01")
    mil02 = await _publish(client, "MIL02")
    await client.patch(f"{ADMIN}/MIL01", json={"status": "review"}, headers=_admin())
    assert await _versions(client, device_headers) == {"MIL01": mil01, "MIL02": mil02}

    await client.patch(f"{ADMIN}/MIL02", json={"status": "retired"}, headers=_admin())
    assert await _versions(client, device_headers) == {"MIL01": mil01}
    gone = await client.get(f"{LATEST}&module=MIL02", headers=device_headers)
    assert gone.status_code == 404


async def test_a_broken_module_does_not_block_the_others(
    client: AsyncClient, device_headers: dict[str, str]
) -> None:
    await _publish(client, "MIL01")
    await _publish(client, "MIL02")
    detail = (await client.get(f"{ADMIN}/MIL02", headers=_admin())).json()
    deleted = await client.delete(
        f"{ADMIN}/MIL02/assets/{detail['assets'][0]['id']}", headers=_admin()
    )
    assert deleted.status_code == 200, deleted.text
    broken = await client.get(f"{LATEST}&module=MIL02", headers=device_headers)
    assert broken.status_code == 409
    fine = await client.get(f"{LATEST}&module=MIL01", headers=device_headers)
    assert fine.status_code == 200


async def test_older_apks_still_get_the_single_newest_package(
    client: AsyncClient, device_headers: dict[str, str]
) -> None:
    await _publish(client, "MIL01")
    mil02 = await _publish(client, "MIL02")
    r = await client.get(LATEST, headers=device_headers)
    assert r.json()["package_version"] == mil02


async def test_modules_needs_a_device_and_the_right_profile(
    client: AsyncClient, device_headers: dict[str, str]
) -> None:
    assert (await client.get(MODULES)).status_code == 401
    wrong = await client.get(
        "/api/v1/packages/modules?profile=HOUSEHOLD", headers=device_headers
    )
    assert wrong.status_code == 403
    unknown = await client.get("/api/v1/packages/modules?profile=X", headers=device_headers)
    assert unknown.status_code == 422
