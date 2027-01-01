"""Asset upload + local storage (WFP-EP-1 story: upload UI backend half).

Uploads stream through the real app to a per-test tmp storage dir:
ASSET_STORAGE_DIR is pointed at tmp_path by monkeypatching
admin_content.get_settings (the endpoints read settings at request time),
so nothing ever lands in the repo's var/. The stored path is deterministic
(asset_key + language + a whitelisted extension), sha256/size are computed
while streaming, and content-type drives asset_type derivation, the fake
MP3 payload is deliberately past the 1 MiB streaming chunk so the chunked
write path is exercised, and the PNG is a real decoded 1x1 image.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1 import admin_content
from app.core.config import Settings
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_admin_token,
    create_device_token,
)
from app.models import AuditLog, ModuleAsset
from app.services.content_registry import seed_modules
from tests.conftest import TEST_DEVICE

ADMIN_API = "/api/v1/admin"

ASSET_ROW_FIELDS = {
    "id",
    "module_code",
    "module_title",
    "audience_track",
    "asset_key",
    "asset_type",
    "language",
    "file_uri",
    "sha256",
    "duration_sec",
    "size_bytes",
    "updated_at_utc",
}


def _png_bytes(pixel: bytes) -> bytes:
    """A real 1x1 RGBA PNG built from valid chunks (CRC-checked), not a blob."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
    # One scanline: filter byte 0 + the 4 RGBA bytes of the single pixel.
    idat = chunk(b"IDAT", zlib.compress(b"\x00" + pixel))
    return b"\x89PNG\r\n\x1a\n" + header + idat + chunk(b"IEND", b"")


PNG_RED = _png_bytes(b"\xff\x00\x00\xff")
PNG_GREEN = _png_bytes(b"\x00\xff\x00\xff")

# Fake MP3: bytes are arbitrary (content-type drives validation), sized past
# the 1 MiB streaming chunk boundary.
MP3_BYTES = b"ID3" + (b"\xff\xfb" + bytes(range(256))) * 10_240


def _admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


def _patch_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides: int
) -> Path:
    """Point asset storage at a tmp dir, never the repo's var/."""
    storage = tmp_path / "assets"
    settings = Settings(asset_storage_dir=str(storage), **overrides)
    monkeypatch.setattr(admin_content, "get_settings", lambda: settings)
    return storage


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        await seed_modules(s)


async def _upload(
    client: AsyncClient,
    *,
    module_code: str = "MIL01",
    asset_key: str = "welcome_audio",
    language: str = "samburu",
    filename: str = "welcome_audio.mp3",
    content: bytes = MP3_BYTES,
    content_type: str = "audio/mpeg",
    asset_type: str | None = None,
    headers: dict[str, str] | None = None,
):
    form: dict[str, str] = {"asset_key": asset_key, "language": language}
    if asset_type is not None:
        form["asset_type"] = asset_type
    return await client.post(
        f"{ADMIN_API}/modules/{module_code}/assets/upload",
        headers=headers if headers is not None else _admin_headers(),
        data=form,
        files={"file": (filename, content, content_type)},
    )


async def _module_assets(
    session_maker: async_sessionmaker[AsyncSession], module_code: str
) -> list[ModuleAsset]:
    async with session_maker() as s:
        return list(
            (
                await s.scalars(
                    select(ModuleAsset).where(ModuleAsset.module_code == module_code)
                )
            ).all()
        )


async def _audit_rows(
    session_maker: async_sessionmaker[AsyncSession], *actions: str
) -> list[AuditLog]:
    async with session_maker() as s:
        stmt = select(AuditLog).order_by(AuditLog.occurred_at_utc)
        if actions:
            stmt = stmt.where(AuditLog.action.in_(actions))
        return list((await s.scalars(stmt)).all())


def _asset_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "asset_key": "welcome_audio",
        "asset_type": "audio",
        "language": "samburu",
        "file_uri": "https://cdn.example.org/mil01/welcome_samburu.mp3",
        "sha256": "a" * 64,
        "duration_sec": 120,
        "size_bytes": 5_000_000,
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------- upload ----


async def test_upload_png_registers_row_and_writes_file(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    storage = _patch_storage(monkeypatch, tmp_path)

    r = await _upload(
        client,
        asset_key="welcome_image",
        filename="welcome_image.png",
        content=PNG_RED,
        content_type="image/png",
    )
    assert r.status_code == 201, r.text
    asset = r.json()
    assert set(asset) == {
        "id",
        "module_code",
        "asset_key",
        "asset_type",
        "language",
        "file_uri",
        "sha256",
        "duration_sec",
        "size_bytes",
        "updated_at_utc",
    }
    assert asset["module_code"] == "MIL01"
    assert asset["asset_type"] == "image"  # derived from image/png
    assert asset["sha256"] == hashlib.sha256(PNG_RED).hexdigest()
    assert asset["size_bytes"] == len(PNG_RED)
    assert asset["duration_sec"] is None  # duration extraction is out of scope

    # Deterministic stored path: storage dir / module / key__language.ext.
    assert asset["file_uri"] == f"{storage}/MIL01/welcome_image__samburu.png"
    on_disk = Path(asset["file_uri"])
    assert on_disk.read_bytes() == PNG_RED

    # DB truth + audit with the same detail shape as the JSON endpoint.
    rows = await _module_assets(session_maker, "MIL01")
    assert len(rows) == 1
    audits = await _audit_rows(session_maker, "ASSET_UPSERTED")
    assert len(audits) == 1
    assert audits[0].target == "MIL01"
    assert audits[0].actor_role == ROLE_ADMIN
    assert audits[0].detail == {
        "asset_key": "welcome_image",
        "language": "samburu",
        "created": True,
    }

    # Nothing leaked into the repo working tree: the test writes only to its
    # tmp_path storage. A dev server may legitimately hold var/assets from
    # real uploads, so scope the check to THIS test's file, never assert
    # global directory absence the test does not own.
    assert not (Path("var") / "assets" / "MIL01" / "welcome_image__samburu.png").exists()


async def test_upload_mp3_multi_chunk_and_type_derivation(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    # ~2.5 MiB of fake audio: > two 1 MiB streaming chunks, never slurped.
    assert len(MP3_BYTES) > 2 * 1024 * 1024
    r = await _upload(client, asset_key="welcome_audio")
    assert r.status_code == 201, r.text
    asset = r.json()
    assert asset["asset_type"] == "audio"  # derived from audio/mpeg
    assert asset["sha256"] == hashlib.sha256(MP3_BYTES).hexdigest()
    assert asset["size_bytes"] == len(MP3_BYTES)
    assert Path(asset["file_uri"]).read_bytes() == MP3_BYTES


async def test_upload_english_language_accepted(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Programme English is a governed upload language: an 'en' upload
    registers exactly like Samburu or Swahili, so review and facilitator
    guide audio can be authored in place too."""
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    r = await _upload(client, asset_key="welcome_audio", language="en")
    assert r.status_code == 201, r.text
    asset = r.json()
    assert asset["language"] == "en"
    assert asset["file_uri"].endswith("welcome_audio__en.mp3")


async def test_upload_upsert_replaces_file_and_row(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    first = await _upload(
        client,
        asset_key="welcome_image",
        filename="welcome_image.png",
        content=PNG_RED,
        content_type="image/png",
    )
    assert first.status_code == 201, first.text

    second = await _upload(
        client,
        asset_key="welcome_image",
        filename="welcome_image.png",
        content=PNG_GREEN,
        content_type="image/png",
    )
    assert second.status_code == 200, second.text
    replaced = second.json()
    assert replaced["id"] == first.json()["id"]  # same (module, key, language) row
    assert replaced["sha256"] == hashlib.sha256(PNG_GREEN).hexdigest()
    assert replaced["size_bytes"] == len(PNG_GREEN)
    assert Path(replaced["file_uri"]).read_bytes() == PNG_GREEN

    # One row, one stored file, no .part leftovers.
    assert len(await _module_assets(session_maker, "MIL01")) == 1
    stored = sorted(
        p.name for p in (tmp_path / "assets" / "MIL01").iterdir() if p.is_file()
    )
    assert stored == ["welcome_image__samburu.png"]

    # Audit trail: created=True then created=False for the same key.
    audits = await _audit_rows(session_maker, "ASSET_UPSERTED")
    assert [a.detail["created"] for a in audits] == [True, False]
    assert all(a.detail["asset_key"] == "welcome_image" for a in audits)


async def test_upload_new_extension_removes_previous_file(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    png = await _upload(
        client,
        asset_key="hero_image",
        filename="hero.png",
        content=PNG_RED,
        content_type="image/png",
    )
    assert png.status_code == 201, png.text

    # Same key + language, new extension → the old file is stale and removed.
    jpg = await _upload(
        client,
        asset_key="hero_image",
        filename="hero.jpg",
        content=b"\xff\xd8\xff\xe0JFIF replacement bytes",
        content_type="image/jpeg",
    )
    assert jpg.status_code == 200, jpg.text
    row = jpg.json()
    assert row["file_uri"].endswith("hero_image__samburu.jpg")
    assert not (tmp_path / "assets" / "MIL01" / "hero_image__samburu.png").exists()
    assert (tmp_path / "assets" / "MIL01" / "hero_image__samburu.jpg").is_file()
    assert len(await _module_assets(session_maker, "MIL01")) == 1


async def test_upload_rejections(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    storage = _patch_storage(monkeypatch, tmp_path)

    # Unknown module → honest 404 before anything touches disk.
    r = await _upload(client, module_code="NOPE01")
    assert r.status_code == 404
    assert "NOPE01" in r.json()["detail"]

    # asset_key must be the same closed pattern the JSON endpoint enforces.
    r = await _upload(client, asset_key="Welcome-Audio!")
    assert r.status_code == 422
    assert "asset_key" in r.json()["detail"]

    # Closed language set.
    r = await _upload(client, language="english")
    assert r.status_code == 422
    assert "english" in r.json()["detail"]

    # Unusable content-type with no explicit asset_type → honest 422.
    r = await _upload(client, content_type="application/pdf")
    assert r.status_code == 422
    assert "content-type" in r.json()["detail"].lower()

    # A file part with no content-type header at all (httpx guesses one
    # from the filename, so build the multipart by hand) is equally honest.
    boundary = "asset-upload-test-boundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="asset_key"\r\n\r\n'
        "welcome_audio\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="language"\r\n\r\n'
        "samburu\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="welcome_audio.mp3"'
        "\r\n\r\n"
    ).encode() + MP3_BYTES[:1024] + f"\r\n--{boundary}--\r\n".encode()
    r = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets/upload",
        headers={
            **_admin_headers(),
            "content-type": f"multipart/form-data; boundary={boundary}",
        },
        content=body,
    )
    assert r.status_code == 422
    assert "asset_type" in r.json()["detail"]

    # Explicit asset_type must still be a member of the closed set.
    r = await _upload(client, asset_type="spreadsheet")
    assert r.status_code == 422
    assert "asset_type" in r.json()["detail"]

    # Nothing was written: no row, no directory, no audit.
    assert await _module_assets(session_maker, "MIL01") == []
    assert not storage.exists()
    assert await _audit_rows(session_maker, "ASSET_UPSERTED") == []

    # An explicit asset_type overrides content-type derivation.
    r = await _upload(
        client,
        asset_key="poster_image",
        filename="poster.bin",
        content=b"opaque poster bytes",
        content_type="application/octet-stream",
        asset_type="image",
    )
    assert r.status_code == 201, r.text
    assert r.json()["asset_type"] == "image"
    assert r.json()["file_uri"].endswith("poster_image__samburu.bin")

    # A dotless filename stores no extension, the basename never
    # masquerades as one.
    r = await _upload(
        client,
        asset_key="dotless_audio",
        filename="dotless_audio",
        content=b"raw audio bytes",
    )
    assert r.status_code == 201, r.text
    assert r.json()["file_uri"].endswith("dotless_audio__samburu")


async def test_upload_over_size_limit_413_and_partial_deleted(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    storage = _patch_storage(monkeypatch, tmp_path, asset_upload_max_bytes=4096)

    r = await _upload(client)  # ~2.5 MiB payload against a 4 KiB cap
    assert r.status_code == 413, r.text
    assert "exceeds" in r.json()["detail"]

    # The partial file was discarded, no files anywhere under storage.
    assert not any(p.is_file() for p in storage.rglob("*"))

    # No row, no audit; the module is still asset-free.
    assert await _module_assets(session_maker, "MIL01") == []
    assert await _audit_rows(session_maker, "ASSET_UPSERTED") == []


# ------------------------------------------------------------------ RBAC ----


async def test_upload_rbac(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    storage = _patch_storage(monkeypatch, tmp_path)
    me = _me_headers()

    # ME_READONLY cannot upload, and the refusal happens before any disk write.
    r = await _upload(client, headers=me)
    assert r.status_code == 403
    assert not storage.exists()

    # No token / garbage token / device token → 401 on every new endpoint.
    assert (await _upload(client, headers={})).status_code == 401
    assert (
        await _upload(client, headers={"authorization": "Bearer garbage"})
    ).status_code == 401
    device = {"authorization": f"Bearer {create_device_token(TEST_DEVICE)}"}
    assert (await _upload(client, headers=device)).status_code == 401
    assert (await client.get(f"{ADMIN_API}/assets")).status_code == 401
    assert (
        await client.get(f"{ADMIN_API}/assets/00000000-0000-0000-0000-000000000000/file")
    ).status_code == 401

    # ME_READONLY keeps full READ access once an asset exists.
    uploaded = await _upload(client, filename="welcome_audio.mp3")
    assert uploaded.status_code == 201, uploaded.text
    assert (await client.get(f"{ADMIN_API}/assets", headers=me)).status_code == 200
    assert (
        await client.get(f"{ADMIN_API}/assets/{uploaded.json()['id']}/file", headers=me)
    ).status_code == 200

    # The rejected attempts wrote nothing: one row, one audit row.
    assert len(await _module_assets(session_maker, "MIL01")) == 1
    assert len(await _audit_rows(session_maker, "ASSET_UPSERTED")) == 1


# ------------------------------------------------------------ asset list ----


async def test_list_assets_joins_module_fields_and_orders(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    uploaded = await _upload(
        client,
        asset_key="welcome_image",
        filename="welcome_image.png",
        content=PNG_RED,
        content_type="image/png",
    )
    assert uploaded.status_code == 201, uploaded.text

    # A second asset via the JSON bookkeeping endpoint on another module.
    r = await client.post(
        f"{ADMIN_API}/modules/MIL02/assets",
        headers=_admin_headers(),
        json=_asset_body(asset_key="jingle_close", language="sw"),
    )
    assert r.status_code == 201, r.text

    r = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 2
    assert all(set(row) == ASSET_ROW_FIELDS for row in rows)

    # Newest update first (the MIL02 registration happened after the upload).
    assert rows[0]["module_code"] == "MIL02"
    assert rows[0]["module_title"] == "Nutrition support for a healthy mother and a growing baby"
    assert rows[0]["audience_track"] == "MIL"

    # The uploaded row carries the module join fields + the storage facts.
    uploaded_row = rows[1]
    assert uploaded_row["id"] == uploaded.json()["id"]
    assert uploaded_row["module_title"] == "Our Vision for a Happy, Healthy Family"
    assert uploaded_row["audience_track"] == "MIL"
    assert uploaded_row["asset_type"] == "image"
    assert uploaded_row["sha256"] == hashlib.sha256(PNG_RED).hexdigest()
    assert uploaded_row["size_bytes"] == len(PNG_RED)


async def test_list_assets_caps_at_200_rows(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_maker)

    # 201 registered assets via the JSON endpoint (fast, no disk involved).
    for i in range(201):
        r = await client.post(
            f"{ADMIN_API}/modules/MIL01/assets",
            headers=_admin_headers(),
            json=_asset_body(asset_key=f"bulk_key_{i:04d}"),
        )
        assert r.status_code == 201, r.text

    r = await client.get(f"{ADMIN_API}/assets", headers=_admin_headers())
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 200
    assert all(row["module_code"] == "MIL01" for row in rows)


# ----------------------------------------------------------- file stream ----


async def test_get_asset_file_streams_bytes(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    uploaded = await _upload(
        client,
        asset_key="welcome_image",
        filename="welcome_image.png",
        content=PNG_RED,
        content_type="image/png",
    )
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]

    r = await client.get(f"{ADMIN_API}/assets/{asset_id}/file", headers=_admin_headers())
    assert r.status_code == 200, r.text
    assert r.content == PNG_RED
    assert r.headers["content-length"] == str(len(PNG_RED))
    assert r.headers["content-type"] == "image/png"


async def test_get_asset_file_404s_honestly(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    # Unknown asset id.
    r = await client.get(
        f"{ADMIN_API}/assets/00000000-0000-0000-0000-000000000000/file",
        headers=_admin_headers(),
    )
    assert r.status_code == 404
    assert "not found" in r.json()["detail"]

    # Deleted out-of-band while the row still points at it.
    uploaded = await _upload(
        client,
        asset_key="welcome_image",
        filename="welcome_image.png",
        content=PNG_RED,
        content_type="image/png",
    )
    assert uploaded.status_code == 201, uploaded.text
    asset = uploaded.json()
    Path(asset["file_uri"]).unlink()
    r = await client.get(f"{ADMIN_API}/assets/{asset['id']}/file", headers=_admin_headers())
    assert r.status_code == 404
    assert "missing on disk" in r.json()["detail"]

    # External URIs registered via the JSON endpoint are never served.
    r = await client.post(
        f"{ADMIN_API}/modules/MIL02/assets",
        headers=_admin_headers(),
        json=_asset_body(asset_key="cdn_audio"),
    )
    assert r.status_code == 201, r.text
    cdn_id = r.json()["id"]
    r = await client.get(f"{ADMIN_API}/assets/{cdn_id}/file", headers=_admin_headers())
    assert r.status_code == 404
    assert "local storage" in r.json()["detail"]

    # A traversal-shaped URI is refused, not read from disk.
    r = await client.post(
        f"{ADMIN_API}/modules/MIL02/assets",
        headers=_admin_headers(),
        json=_asset_body(asset_key="evil_audio", file_uri="/etc/passwd"),
    )
    assert r.status_code == 201, r.text
    evil_id = r.json()["id"]
    r = await client.get(f"{ADMIN_API}/assets/{evil_id}/file", headers=_admin_headers())
    assert r.status_code == 404
    assert "local storage" in r.json()["detail"]


# ------------------------------------------------------------ text assets ----


async def test_text_upsert_writes_file_and_reads_back(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Document slots are authored as text: the typed prompts land on disk
    as the same .txt an upload would produce, and the read endpoint loads
    the authoring textarea with exactly what was saved."""
    await _seed(session_maker)
    storage = _patch_storage(monkeypatch, tmp_path)

    prompts = "What helped you during that time?\nWho supported you?\n"
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets/text",
        headers=_admin_headers(),
        json={
            "asset_key": "prompts_m1_b5",
            "language": "en",
            "content": prompts,
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["asset_type"] == "document"
    assert body["size_bytes"] == len(prompts.encode("utf-8"))
    assert body["sha256"] == hashlib.sha256(prompts.encode("utf-8")).hexdigest()

    stored = storage / "MIL01" / "prompts_m1_b5__en.txt"
    assert stored.is_file()
    assert stored.read_text(encoding="utf-8") == prompts

    # Upsert: saving again replaces the row (200) and the file.
    res2 = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets/text",
        headers=_admin_headers(),
        json={
            "asset_key": "prompts_m1_b5",
            "language": "en",
            "content": prompts + "What did you learn?\n",
        },
    )
    assert res2.status_code == 200
    assert res2.json()["size_bytes"] > body["size_bytes"]

    read = await client.get(
        f"{ADMIN_API}/modules/MIL01/assets/prompts_m1_b5/text",
        params={"language": "en"},
        headers=_admin_headers(),
    )
    assert read.status_code == 200
    assert read.json()["content"] == prompts + "What did you learn?\n"


async def test_text_upsert_rejections(
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same closed-set validation as uploads: bad keys and unknown languages
    get the honest 422, a missing document is a 404, and readonly can save
    nothing."""
    await _seed(session_maker)
    _patch_storage(monkeypatch, tmp_path)

    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets/text",
        headers=_admin_headers(),
        json={"asset_key": "NOT-VALID", "language": "en", "content": "x"},
    )
    assert res.status_code == 422
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets/text",
        headers=_admin_headers(),
        json={"asset_key": "prompts_m1_b5", "language": "klingon", "content": "x"},
    )
    assert res.status_code == 422
    res = await client.post(
        f"{ADMIN_API}/modules/MIL01/assets/text",
        headers=_me_headers(),
        json={"asset_key": "prompts_m1_b5", "language": "en", "content": "x"},
    )
    assert res.status_code == 403
    res = await client.get(
        f"{ADMIN_API}/modules/MIL01/assets/prompts_m1_b5/text",
        params={"language": "en"},
        headers=_admin_headers(),
    )
    assert res.status_code == 404
