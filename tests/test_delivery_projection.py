"""Typed delivery projections — ingest → session_records/attendance_records
→ admin session reads. Full wire-shaped payloads through the real ingest
path (gzip + device auth), then the admin read side.
"""
from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import AttendanceRecord, SessionRecord
from tests.conftest import TEST_DEVICE, make_batch
from tests.test_api import gz

ADMIN_HEADERS = {
    "authorization": "Bearer " + create_admin_token("admin@test.org", ROLE_ADMIN)
}
READONLY_HEADERS = {
    "authorization": "Bearer " + create_admin_token("me@test.org", ROLE_ME_READONLY)
}

GROUP = "GRP-PRJ-01"
SESSION_UUID = "44444444-4444-4444-8444-444444444001"
ATT_UUID_P1 = "44444444-4444-4444-8444-444444444011"
ATT_UUID_P2 = "44444444-4444-4444-8444-444444444012"


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return ADMIN_HEADERS


@pytest.fixture
def readonly_headers() -> dict[str, str]:
    return READONLY_HEADERS


def _session_payload(**over: object) -> dict:
    payload = {
        "session_uuid": SESSION_UUID,
        "timestamp_local": "2027-01-04T10:00:00+03:00",
        "monotonic_ms": 9_000_000,
        "boot_sequence_id": 1,
        "device_profile": "FACILITATOR",
        "delivery_mode": "GROUP_FACILITATED",
        "audience_track": "MIL",
        "module_id": "MIL05",
        "content_version": "mil_pkg_v1.0.0",
        "facilitator_code": "FAC-001",
        "group_cohort_id": GROUP,
        "attendees_registered_count": 5,
        "attendees_guest_count": 1,
        "session_date_local": "2027-01-04",
        "started_at_local": "2027-01-04T10:00:00+03:00",
        "ended_at_local": "2027-01-04T11:02:00+03:00",
        "active_duration_sec": 3720,
        "paused_duration_sec": 0,
        "start_monotonic_ms": 8_999_000,
        "completion_status": "IN_PROGRESS",
        "recap_video_completed": 0,
        "support_requested": 0,
    }
    payload.update(over)
    return payload


def _attendance_payload(att_uuid: str, participant: str, **over: object) -> dict:
    payload = {
        "attendance_uuid": att_uuid,
        "session_uuid": SESSION_UUID,
        "timestamp_local": "2027-01-04T10:05:00+03:00",
        "monotonic_ms": 9_100_000,
        "boot_sequence_id": 1,
        "group_cohort_id": GROUP,
        "participant_code": participant,
        "display_label": "Participant 01",
        "present": 1,
        "pin_display": "0182",
        "ivr_linked": 0,
        "ivr_link_consent": 0,
        "recorded_at_local": "2027-01-04T10:05:00+03:00",
    }
    payload.update(over)
    return payload


def _batch(rows: list[dict]) -> dict:
    batch = make_batch(rows=len(rows), batch_uuid=str(uuid.uuid4()))
    batch["rows"] = rows
    return batch


def _row(entity_table: str, entity_uuid: str, payload: dict) -> dict:
    return {
        "entity_table": entity_table,
        "entity_uuid": entity_uuid,
        "payload": payload,
    }


async def _post(client: AsyncClient, device_headers: dict, batch: dict):
    body, sha = gz(batch)
    return await client.post(
        "/api/v1/sync/batch",
        content=body,
        headers={
            **device_headers,
            "content-encoding": "gzip",
            "content-type": "application/json",
            "x-payload-sha256": sha,
            "x-contract-version": "1.0.0",
            "x-device-id": TEST_DEVICE,
        },
    )


@pytest_asyncio.fixture
async def delivered(
    client: AsyncClient, device_headers: dict
) -> None:
    """One session (in progress) + two attendance rows (one present)."""
    batch = _batch(
        [
            _row("sessions", SESSION_UUID, _session_payload()),
            _row(
                "attendance_records",
                ATT_UUID_P1,
                _attendance_payload(ATT_UUID_P1, "GRP-PRJ-01-P01"),
            ),
            _row(
                "attendance_records",
                ATT_UUID_P2,
                _attendance_payload(ATT_UUID_P2, "GRP-PRJ-01-P02", present=0),
            ),
        ]
    )
    r = await _post(client, device_headers, batch)
    assert r.status_code == 200, r.text
    ack = r.json()
    assert ack["accepted"] == 3 and ack["deduped"] == 0


@pytest.mark.asyncio
async def test_ingest_projects_typed_rows(
    client, device_headers, session_maker, delivered
) -> None:
    async with session_maker() as s:
        session = await s.get(SessionRecord, SESSION_UUID)
        assert session is not None
        assert session.module_id == "MIL05"
        assert session.group_cohort_id == GROUP
        assert session.completion_status == "IN_PROGRESS"
        assert session.attendees_registered_count == 5
        assert session.tablet_device_id == TEST_DEVICE

        attendance = (
            await s.scalars(
                select(AttendanceRecord).order_by(AttendanceRecord.participant_code)
            )
        ).all()
        assert len(attendance) == 2
        first = attendance[0]
        assert first.present is True
        assert first.pin_display == "0182"
        assert first.ivr_linked is False
        # §04: raw local digits never exist on the wire or in the projection.
        assert not hasattr(first, "ivr_mobile_local")


@pytest.mark.asyncio
async def test_projection_latest_wins_never_regresses(
    client, device_headers, session_maker, delivered
) -> None:
    """A NEWER session snapshot updates the projection (module chosen later,
    completion); a STRICTLY OLDER snapshot is skipped — the projection
    can never regress to an earlier state."""
    newer = _batch(
        [
            _row(
                "sessions",
                SESSION_UUID,
                _session_payload(
                    monotonic_ms=9_500_000,
                    module_id="MIL06",
                    completion_status="COMPLETED",
                    ended_at_local="2027-01-04T11:05:00+03:00",
                ),
            )
        ]
    )
    r = await _post(client, device_headers, newer)
    assert r.status_code == 200
    assert r.json()["deduped"] == 1  # latest-wins update counts as deduped

    stale = _batch(
        [
            _row(
                "sessions",
                SESSION_UUID,
                _session_payload(
                    monotonic_ms=8_000_000, completion_status="PAUSED"
                ),
            )
        ]
    )
    r = await _post(client, device_headers, stale)
    assert r.status_code == 200

    async with session_maker() as s:
        session = await s.get(SessionRecord, SESSION_UUID)
        assert session.module_id == "MIL06"
        assert session.completion_status == "COMPLETED"
        assert session.ended_at_local == "2027-01-04T11:05:00+03:00"


@pytest.mark.asyncio
async def test_admin_sessions_list_and_detail(
    client, device_headers, admin_headers, readonly_headers, delivered
) -> None:
    r = await client.get("/api/v1/admin/sessions", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 1
    item = body[0]
    assert item["session_uuid"] == SESSION_UUID
    assert item["group_cohort_id"] == GROUP
    assert item["module_id"] == "MIL05"
    assert item["present_count"] == 1
    assert item["completion_status"] == "IN_PROGRESS"

    # Filters narrow honestly.
    r = await client.get(
        "/api/v1/admin/sessions",
        params={"group_code": "GRP-PRJ-NONE"},
        headers=admin_headers,
    )
    assert r.json() == []

    # Read-only staff may read.
    r = await client.get(
        "/api/v1/admin/sessions", headers=readonly_headers
    )
    assert r.status_code == 200

    # Unauthenticated rejected.
    r = await client.get("/api/v1/admin/sessions")
    assert r.status_code == 401

    r = await client.get(
        "/api/v1/admin/sessions/" + SESSION_UUID, headers=admin_headers
    )
    assert r.status_code == 200
    detail = r.json()
    assert detail["session"]["present_count"] == 1
    assert detail["session"]["attendees_registered_count"] == 5
    codes = [a["participant_code"] for a in detail["attendance"]]
    assert codes == ["GRP-PRJ-01-P01", "GRP-PRJ-01-P02"]
    assert detail["attendance"][0]["present"] is True
    assert detail["attendance"][1]["present"] is False

    r = await client.get(
        "/api/v1/admin/sessions/00000000-0000-0000-8000-000000000000",
        headers=admin_headers,
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_cohort_detail_carries_session_stats(
    client,
    device_headers,
    admin_headers,
    session_maker,
    delivered,
) -> None:
    # Build a minimal cohort to read the group read model with stats.
    from app.models import Cohort, Community, Participant

    async with session_maker() as s:
        community = Community(
            community_code="COM-PRJ-01", display_name="Projection Community"
        )
        s.add(community)
        await s.flush()
        cohort = Cohort(
            group_code=GROUP,
            community_id=community.id,
            audience="MIL",
            cohort_name="Projection test group",
            roster_size=6,
        )
        s.add(cohort)
        await s.flush()
        # The attendance denominator is the ACTIVE roster — seed the six
        # rows the register roll-call would have been taken against.
        for n in range(1, 7):
            s.add(
                Participant(
                    participant_code=f"{GROUP}-P{n:02d}",
                    cohort_id=cohort.id,
                    preferred_language="samburu",
                    active=True,
                )
            )
        await s.commit()

    r = await client.get("/api/v1/admin/cohorts/" + GROUP, headers=admin_headers)
    assert r.status_code == 200
    stats = r.json()["sessions"]
    assert stats["sessions_total"] == 1
    assert stats["sessions_completed"] == 0
    assert stats["last_session_date_local"] == "2027-01-04"
    assert stats["last_session_module_id"] == "MIL05"
    assert stats["registered_total"] == 5
    assert stats["guests_total"] == 1
    # Average attendance: 5 registered / (6 active roster x 1 session) = 83.3%
    assert stats["attendance_rate_pct"] == 83.3
