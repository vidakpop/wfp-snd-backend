"""API tests: idempotent gzip sync, device revocation, contract gating, stubs."""

import gzip
import hashlib
import json
import uuid

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import SyncedEntity
from tests.conftest import TEST_DEVICE, make_batch


def gz(body: dict) -> tuple[bytes, str]:
    raw = json.dumps(body).encode()
    return gzip.compress(raw), hashlib.sha256(raw).hexdigest()


async def test_health_reports_contract_version(client: AsyncClient):
    r = await client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["contract_version"] == "1.0.1"
    assert r.json()["status"] == "ok"


async def test_device_check_active(client: AsyncClient, device_headers: dict):
    r = await client.post("/api/v1/auth/device-check", headers=device_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["tablet_device_id"] == TEST_DEVICE
    assert body["revoked"] is False


async def test_revoked_device_is_locked_out(client: AsyncClient, revoked_headers: dict):
    r = await client.post("/api/v1/auth/device-check", headers=revoked_headers)
    assert r.status_code == 401
    assert r.json()["detail"] == "401_REVOKED"


async def test_sync_requires_device_token(client: AsyncClient):
    r = await client.post("/api/v1/sync/batch", json=make_batch())
    assert r.status_code == 401


async def test_sync_batch_gzip_idempotent_double_upload(
    client: AsyncClient,
    device_headers: dict,
    session_maker: async_sessionmaker[AsyncSession],
):
    batch = make_batch(rows=2)
    body, sha = gz(batch)
    headers = {
        **device_headers,
        "content-encoding": "gzip", "content-type": "application/json",
        "x-payload-sha256": sha,
        "x-contract-version": "1.0.0",
        "x-device-id": TEST_DEVICE,
    }

    # First upload: both rows accepted.
    r1 = await client.post("/api/v1/sync/batch", content=body, headers=headers)
    assert r1.status_code == 200, r1.text
    ack1 = r1.json()
    assert ack1["accepted"] == 2 and ack1["deduped"] == 0
    assert len(ack1["ack_token"]) == 64

    # Flaky-3G retry / USB + Wi-Fi double upload: ZERO duplicates.
    r2 = await client.post("/api/v1/sync/batch", content=body, headers=headers)
    assert r2.status_code == 200
    ack2 = r2.json()
    assert ack2["accepted"] == 0 and ack2["deduped"] == 2

    async with session_maker() as s:
        count = await s.scalar(select(func.count()).select_from(SyncedEntity))
        assert count == 2  # A08: duplicate uploads produce zero duplicate rows


async def test_sync_latest_wins_on_entity_update(
    client: AsyncClient,
    device_headers: dict,
    session_maker: async_sessionmaker[AsyncSession],
):
    """A resent entity_uuid carries a NEWER snapshot: the stored payload must
    update (single-writer per device). First-wins dedupe froze every entity
    at its first sync - an attendance row linked to an IVR number, a session
    advancing blocks, guest counts never reached the reporting layer."""
    batch1 = make_batch(rows=1, batch_uuid=str(uuid.uuid4()))
    body1, sha1 = gz(batch1)
    headers1 = {
        **device_headers,
        "content-encoding": "gzip", "content-type": "application/json",
        "x-payload-sha256": sha1,
        "x-contract-version": "1.0.0",
        "x-device-id": TEST_DEVICE,
    }
    r1 = await client.post("/api/v1/sync/batch", content=body1, headers=headers1)
    assert r1.status_code == 200
    assert r1.json()["accepted"] == 1

    entity_uuid = batch1["rows"][0]["entity_uuid"]
    batch2 = make_batch(rows=1, batch_uuid=str(uuid.uuid4()))
    batch2["rows"][0]["entity_uuid"] = entity_uuid
    batch2["rows"][0]["payload"]["completion_status"] = "SAVED_INCOMPLETE"
    body2, sha2 = gz(batch2)
    headers2 = {
        **device_headers,
        "content-encoding": "gzip", "content-type": "application/json",
        "x-payload-sha256": sha2,
        "x-contract-version": "1.0.0",
        "x-device-id": TEST_DEVICE,
    }
    r2 = await client.post("/api/v1/sync/batch", content=body2, headers=headers2)
    assert r2.status_code == 200
    assert r2.json()["deduped"] == 1  # updated the existing row, not inserted

    async with session_maker() as s:
        count = await s.scalar(select(func.count()).select_from(SyncedEntity))
        assert count == 1  # still one row per entity_uuid
        row = (
            await s.execute(select(SyncedEntity).where(SyncedEntity.entity_uuid == entity_uuid))
        ).scalar_one()
        assert row.payload["completion_status"] == "SAVED_INCOMPLETE"  # latest won


async def test_sync_clock_reconciliation_flags_1970_reset(
    client: AsyncClient,
    device_headers: dict,
    session_maker: async_sessionmaker[AsyncSession],
):
    batch = make_batch(batch_uuid=str(uuid.uuid4()))
    batch["header"]["initiated_at_local"] = "1970-01-01T00:00:00+03:00"
    body, sha = gz(batch)
    headers = {
        **device_headers,
        "x-payload-sha256": sha,
        "content-encoding": "gzip",
        "content-type": "application/json",
    }
    r = await client.post("/api/v1/sync/batch", content=body, headers=headers)
    assert r.status_code == 200
    # 1970 reset: skew is enormous and the batch must be flagged, not trusted.
    assert abs(r.json()["clock_skew_offset_sec"]) > 300
    async with session_maker() as s:
        statuses = {
            e.clock_trust_status for e in (await s.scalars(select(SyncedEntity))).all()
        }
        assert statuses == {"RESET_RECONSTRUCTED"}


async def test_contract_version_mismatch_rejected(client: AsyncClient, device_headers: dict):
    batch = make_batch(contract_version="2.0.0")
    body, _ = gz(batch)
    r = await client.post(
        "/api/v1/sync/batch",
        content=body,
        headers={**device_headers, "content-encoding": "gzip", "content-type": "application/json"},
    )
    assert r.status_code == 426


async def test_payload_sha_mismatch_rejected(client: AsyncClient, device_headers: dict):
    body, _ = gz(make_batch())
    r = await client.post(
        "/api/v1/sync/batch",
        content=body,
        headers={
            **device_headers,
            "x-payload-sha256": "0" * 64,
            "content-encoding": "gzip",
            "content-type": "application/json",
        },
    )
    assert r.status_code == 400


async def test_phase_1b_stubs_are_honest(client: AsyncClient, device_headers: dict):
    """Excel exports and package delivery are now REAL (auth-guarded) — usb
    upload remains an honest 501 stub until its sprint lands."""
    r = await client.get("/api/v1/reports/wfp-simplified.xlsx")
    assert r.status_code == 401  # real endpoint: auth required, not a stub
    # packages/latest is REAL now (A09 delivery): auth-gated, and an empty
    # registry answers 404 — never a fabricated package. USB stays a stub.
    r = await client.get("/api/v1/packages/latest")
    assert r.status_code == 401  # real endpoint: device auth required
    r = await client.get("/api/v1/packages/latest?profile=FACILITATOR", headers=device_headers)
    assert r.status_code == 404  # real endpoint, no published package yet
    r = await client.post("/api/v1/sync/usb-upload")
    assert r.status_code == 501


async def test_row_payload_timestamps_never_overwritten(
    client: AsyncClient,
    device_headers: dict,
    session_maker: async_sessionmaker[AsyncSession],
):
    batch = make_batch(batch_uuid=str(uuid.uuid4()), rows=1)
    body, sha = gz(batch)
    r = await client.post(
        "/api/v1/sync/batch",
        content=body,
        headers={
            **device_headers,
            "x-payload-sha256": sha,
            "content-encoding": "gzip",
            "content-type": "application/json",
        },
    )
    assert r.status_code == 200
    async with session_maker() as s:
        entity = (await s.scalars(select(SyncedEntity))).first()
        assert entity.payload["timestamp_local"] == "2027-01-04T10:00:00+03:00"
        assert entity.payload["monotonic_ms"] == 9_000_000


async def test_sync_stale_snapshot_never_overwrites_newer(
    client: AsyncClient,
    device_headers: dict,
    session_maker: async_sessionmaker[AsyncSession],
):
    """Reordered cycles: an in-flight batch carrying an OLDER snapshot can
    land AFTER a newer cycle already wrote the entity (flaky 3G). Latest
    CONTENT wins — (boot_sequence_id, monotonic_ms) strictly older is
    skipped; the stored newer payload survives."""
    newer = make_batch(rows=1, batch_uuid=str(uuid.uuid4()))
    entity_uuid = newer["rows"][0]["entity_uuid"]
    newer["rows"][0]["payload"]["monotonic_ms"] = 20_000_000
    newer["rows"][0]["payload"]["completion_status"] = "COMPLETED"

    stale = make_batch(rows=1, batch_uuid=str(uuid.uuid4()))
    stale["rows"][0]["entity_uuid"] = entity_uuid
    stale["rows"][0]["payload"]["monotonic_ms"] = 9_000_000  # older
    stale["rows"][0]["payload"]["completion_status"] = "IN_PROGRESS"

    r_new = await client.post("/api/v1/sync/batch", content=gz(newer)[0], headers={
        **device_headers, "content-encoding": "gzip", "content-type": "application/json",
        "x-payload-sha256": gz(newer)[1], "x-contract-version": "1.0.0", "x-device-id": TEST_DEVICE,
    })
    assert r_new.status_code == 200 and r_new.json()["accepted"] == 1

    r_stale = await client.post("/api/v1/sync/batch", content=gz(stale)[0], headers={
        **device_headers, "content-encoding": "gzip", "content-type": "application/json",
        "x-payload-sha256": gz(stale)[1], "x-contract-version": "1.0.0", "x-device-id": TEST_DEVICE,
    })
    assert r_stale.status_code == 200
    assert r_stale.json()["deduped"] == 1  # skipped as stale, not accepted

    async with session_maker() as s:
        row = (
            await s.execute(select(SyncedEntity).where(SyncedEntity.entity_uuid == entity_uuid))
        ).scalar_one()
        assert row.payload["completion_status"] == "COMPLETED"  # newer survived
        assert row.payload["monotonic_ms"] == 20_000_000


async def test_sync_cross_boot_monotonic_reset_orders_by_boot_first(
    client: AsyncClient,
    device_headers: dict,
    session_maker: async_sessionmaker[AsyncSession],
):
    """monotonic_ms RESETS on reboot: a post-reboot snapshot can carry a
    smaller monotonic_ms but a higher boot_sequence_id — it is NEWER and
    must win over a pre-boot snapshot with a larger monotonic_ms."""
    pre_boot = make_batch(rows=1, batch_uuid=str(uuid.uuid4()))
    entity_uuid = pre_boot["rows"][0]["entity_uuid"]
    pre_boot["rows"][0]["payload"]["monotonic_ms"] = 90_000_000
    pre_boot["rows"][0]["payload"]["boot_sequence_id"] = 3
    pre_boot["rows"][0]["payload"]["completion_status"] = "PAUSED"

    post_boot = make_batch(rows=1, batch_uuid=str(uuid.uuid4()))
    post_boot["rows"][0]["entity_uuid"] = entity_uuid
    post_boot["rows"][0]["payload"]["monotonic_ms"] = 5_000  # smaller!
    post_boot["rows"][0]["payload"]["boot_sequence_id"] = 4  # but newer boot
    post_boot["rows"][0]["payload"]["completion_status"] = "COMPLETED"

    r1 = await client.post("/api/v1/sync/batch", content=gz(pre_boot)[0], headers={
        **device_headers,
        "content-encoding": "gzip",
        "content-type": "application/json",
        "x-payload-sha256": gz(pre_boot)[1],
        "x-contract-version": "1.0.0",
        "x-device-id": TEST_DEVICE,
    })
    assert r1.status_code == 200
    r2 = await client.post("/api/v1/sync/batch", content=gz(post_boot)[0], headers={
        **device_headers,
        "content-encoding": "gzip",
        "content-type": "application/json",
        "x-payload-sha256": gz(post_boot)[1],
        "x-contract-version": "1.0.0",
        "x-device-id": TEST_DEVICE,
    })
    assert r2.status_code == 200

    async with session_maker() as s:
        row = (
            await s.execute(select(SyncedEntity).where(SyncedEntity.entity_uuid == entity_uuid))
        ).scalar_one()
        assert row.payload["completion_status"] == "COMPLETED"  # newer boot won
