"""Admin write actions — alert lifecycle, incident history, device revocation.

Runs on the isolated per-test database (conftest): mutating the real Neon
seed universe from tests would corrupt production state. Every test seeds
its own alert/device rows inside the fixture database.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import AlertEvent, AlertRecord, TabletDevice

ALERT_CODE = "ALT-TST-001"
DEVICE_ID = "TAB-TST-001"


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


@pytest.fixture
def me_headers() -> dict[str, str]:
    return {
        "authorization": (
            f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"
        )
    }


@pytest_asyncio.fixture
async def seeded_alert(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as session:
        session.add(
            AlertRecord(
                alert_code=ALERT_CODE,
                severity="warning",
                alert_type="Device overdue for sync",
                title="Test alert overdue",
                affected_kind="device",
                affected_ref=DEVICE_ID,
                status="open",
            )
        )
        await session.commit()


@pytest_asyncio.fixture
async def seeded_device(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as session:
        session.add(
            TabletDevice(
                tablet_device_id=DEVICE_ID,
                device_profile="FACILITATOR",
                revoked=False,
            )
        )
        await session.commit()


async def _event_count(
    session_maker: async_sessionmaker[AsyncSession],
) -> tuple[int, list[str]]:
    async with session_maker() as session:
        events = (
            await session.scalars(select(AlertEvent).order_by(AlertEvent.created_at_utc))
        ).all()
        return len(events), [e.action for e in events]


# ------------------------------------------------------------------ auth ----


@pytest.mark.asyncio
async def test_writes_require_admin_role(
    client, seeded_alert, seeded_device, me_headers
) -> None:
    """ME_READONLY keeps read access but is refused on every write route."""
    for url in (
        f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge",
        f"/api/v1/admin/alerts/{ALERT_CODE}/resolve",
        f"/api/v1/admin/devices/{DEVICE_ID}/revoke",
        f"/api/v1/admin/devices/{DEVICE_ID}/restore",
    ):
        r = await client.post(url, headers=me_headers)
        assert r.status_code == 403, url
    # ... while the event history read stays open to the read-only role.
    r = await client.get(f"/api/v1/admin/alerts/{ALERT_CODE}/events", headers=me_headers)
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_writes_require_a_token(client, seeded_alert) -> None:
    r = await client.post(f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge")
    assert r.status_code == 401


# ----------------------------------------------------------------- alerts ----


@pytest.mark.asyncio
async def test_acknowledge_open_alert(
    client, session_maker, seeded_alert, admin_headers
) -> None:
    r = await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge",
        headers=admin_headers,
        json={"owner": "Field lead"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "acknowledged"
    assert body["owner"] == "Field lead"

    count, actions = await _event_count(session_maker)
    assert (count, actions) == (1, ["acknowledged"])

    events = (
        await client.get(
            f"/api/v1/admin/alerts/{ALERT_CODE}/events", headers=admin_headers
        )
    ).json()
    assert len(events) == 1
    assert events[0]["action"] == "acknowledged"
    assert events[0]["actor_email"] == "admin@test.org"
    assert events[0]["created_at_utc"]


@pytest.mark.asyncio
async def test_acknowledge_is_idempotent(
    client, session_maker, seeded_alert, admin_headers
) -> None:
    await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge", headers=admin_headers
    )
    r = await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["status"] == "acknowledged"
    # No second lifecycle event for the no-op repeat.
    count, _ = await _event_count(session_maker)
    assert count == 1


@pytest.mark.asyncio
async def test_acknowledge_resolved_alert_conflicts(
    client, seeded_alert, admin_headers
) -> None:
    await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/resolve", headers=admin_headers
    )
    r = await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge", headers=admin_headers
    )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_resolve_records_note_and_event(
    client, session_maker, seeded_alert, admin_headers
) -> None:
    r = await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/resolve",
        headers=admin_headers,
        json={"resolution_note": "Tablet synced after field visit"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "resolved"
    assert body["resolution_note"] == "Tablet synced after field visit"

    count, actions = await _event_count(session_maker)
    assert (count, actions) == (1, ["resolved"])


@pytest.mark.asyncio
async def test_resolve_from_acknowledged_keeps_both_events(
    client, session_maker, seeded_alert, admin_headers
) -> None:
    await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/acknowledge", headers=admin_headers
    )
    r = await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/resolve", headers=admin_headers
    )
    assert r.status_code == 200
    count, actions = await _event_count(session_maker)
    assert (count, actions) == (2, ["acknowledged", "resolved"])


@pytest.mark.asyncio
async def test_resolve_idempotent_note_update_no_new_event(
    client, session_maker, seeded_alert, admin_headers
) -> None:
    await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/resolve",
        headers=admin_headers,
        json={"resolution_note": "first note"},
    )
    r = await client.post(
        f"/api/v1/admin/alerts/{ALERT_CODE}/resolve",
        headers=admin_headers,
        json={"resolution_note": "corrected note"},
    )
    assert r.status_code == 200
    assert r.json()["resolution_note"] == "corrected note"
    count, _ = await _event_count(session_maker)
    assert count == 1


@pytest.mark.asyncio
async def test_unknown_alert_404(client, admin_headers) -> None:
    r = await client.post(
        "/api/v1/admin/alerts/ALT-NOPE/acknowledge", headers=admin_headers
    )
    assert r.status_code == 404
    r = await client.get("/api/v1/admin/alerts/ALT-NOPE/events", headers=admin_headers)
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_empty_history_for_untouched_alert(
    client, seeded_alert, admin_headers
) -> None:
    r = await client.get(
        f"/api/v1/admin/alerts/{ALERT_CODE}/events", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json() == []


# ---------------------------------------------------------------- devices ---


@pytest.mark.asyncio
async def test_revoke_then_restore(client, seeded_device, admin_headers) -> None:
    r = await client.post(
        f"/api/v1/admin/devices/{DEVICE_ID}/revoke", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["revoked"] is True

    # Idempotent: revoking twice does not error.
    r = await client.post(
        f"/api/v1/admin/devices/{DEVICE_ID}/revoke", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["revoked"] is True

    r = await client.post(
        f"/api/v1/admin/devices/{DEVICE_ID}/restore", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json()["revoked"] is False


@pytest.mark.asyncio
async def test_unknown_device_404(client, admin_headers) -> None:
    r = await client.post("/api/v1/admin/devices/TAB-NOPE/revoke", headers=admin_headers)
    assert r.status_code == 404
