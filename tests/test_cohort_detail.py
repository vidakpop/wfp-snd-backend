"""GET /admin/cohorts/{group_code} — the group read model.

Runs on the isolated per-test database (conftest): builds a mini universe
(community → group → roster → facilitator assignment → pinned device) and
asserts the delivery-spine contract end to end. The seeded-universe
assertions against real Neon live in test_admin_programme.py.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, create_admin_token
from app.models import (
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    TabletDevice,
)

COMM_CODE = "COM-CDT-001"
GROUP_CODE = "GRP-CDT-001"
FAC_CODE = "FAC-CDT-001"
PINNED_DEVICE = "TAB-CDT-001"
OTHER_DEVICE = "TAB-CDT-002"


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


@pytest_asyncio.fixture
async def group_universe(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Community + group + 3-person roster + assigned facilitator (with a
    tablet) + one extra device pinned to the group + one unrelated device."""
    async with session_maker() as session:
        community = Community(
            community_code=COMM_CODE, display_name="Detail Test Community"
        )
        session.add(community)
        # Devices FIRST: facilitators.device_id is a real FK — Postgres
        # (CI) enforces it at flush, SQLite never did locally.
        session.add(
            TabletDevice(
                tablet_device_id=PINNED_DEVICE,
                device_profile="FACILITATOR",
                group_cohort_id=GROUP_CODE,
            )
        )
        session.add(
            TabletDevice(
                tablet_device_id=OTHER_DEVICE,
                device_profile="HOUSEHOLD",
            )
        )
        await session.flush()

        facilitator = Facilitator(
            facilitator_code=FAC_CODE,
            display_name="Detail Facilitator",
            device_id=PINNED_DEVICE,
        )
        session.add(facilitator)
        cohort = Cohort(
            group_code=GROUP_CODE,
            community_id=community.id,
            audience="MIL",
            cohort_name="Detail test group",
            roster_size=3,
        )
        session.add(cohort)
        await session.flush()

        session.add(
            FacilitatorAssignment(
                facilitator_id=facilitator.id,
                cohort_id=cohort.id,
                valid_from="2026-12-01",
                is_current=True,
            )
        )
        # A second community's roll-call-only group: empty roster, no devices.
        community2 = Community(
            community_code="COM-CDT-002", display_name="Roll Call Community"
        )
        session.add(community2)
        await session.flush()
        session.add(
            Cohort(
                group_code="GRP-CDT-EMPTY",
                community_id=community2.id,
                audience="PBW",
                cohort_name="Roll-call only",
            )
        )
        await session.flush()
        for n in (1, 2, 3):
            session.add(
                Participant(
                    participant_code=f"GRP-CDT-001-P{n:02d}",
                    cohort_id=cohort.id,
                    preferred_language="samburu",
                    active=n != 3,
                )
            )
        await session.commit()


@pytest.mark.asyncio
async def test_cohort_detail_groups_the_delivery_spine(
    client, group_universe, admin_headers
) -> None:
    r = await client.get(f"/api/v1/admin/cohorts/{GROUP_CODE}", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()

    # Facts + geography.
    assert body["cohort"]["group_code"] == GROUP_CODE
    assert body["cohort"]["audience"] == "MIL"
    assert body["cohort"]["roster_size"] == 3
    # participant_count = ACTIVE roster rows (2 of 3 — one is inactive).
    assert body["cohort"]["participant_count"] == 2
    assert body["community"] == {
        "community_code": COMM_CODE,
        "display_name": "Detail Test Community",
    }

    # Assignment history resolves the facilitator by code.
    (assignment,) = body["cohort"]["assignments"]
    assert assignment["facilitator_code"] == FAC_CODE
    assert assignment["cohort_code"] == GROUP_CODE
    assert assignment["is_current"] is True

    # Roster in register order, honest totals (inactive rows stay listed —
    # the admin roster shows them; only the device manifest filters).
    assert body["participants_total"] == 3
    codes = [p["participant_code"] for p in body["participants"]]
    assert codes == sorted(codes) == [
        "GRP-CDT-001-P01",
        "GRP-CDT-001-P02",
        "GRP-CDT-001-P03",
    ]
    assert all(p["cohort_code"] == GROUP_CODE for p in body["participants"])

    # Devices that pull this roster: pinned tablet only — the unrelated
    # household device is out of scope.
    device_ids = [d["tablet_device_id"] for d in body["devices"]]
    assert device_ids == [PINNED_DEVICE]

    # Session stats are honest zeros before any delivery syncs.
    assert body["sessions"] == {
        "sessions_total": 0,
        "sessions_completed": 0,
        "last_session_date_local": None,
        "last_session_module_id": None,
        "registered_total": 0,
        "guests_total": 0,
        "attendance_rate_pct": None,
    }


@pytest.mark.asyncio
async def test_cohort_detail_roster_paging(client, group_universe, admin_headers) -> None:
    r = await client.get(
        f"/api/v1/admin/cohorts/{GROUP_CODE}",
        params={"roster_limit": 2, "roster_offset": 1},
        headers=admin_headers,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["participants_total"] == 3
    assert [p["participant_code"] for p in body["participants"]] == [
        "GRP-CDT-001-P02",
        "GRP-CDT-001-P03",
    ]


@pytest.mark.asyncio
async def test_cohort_detail_roll_call_only_group(
    client, group_universe, admin_headers
) -> None:
    r = await client.get("/api/v1/admin/cohorts/GRP-CDT-EMPTY", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["participants"] == []
    assert body["participants_total"] == 0
    assert body["devices"] == []
    assert body["community"] == {
        "community_code": "COM-CDT-002",
        "display_name": "Roll Call Community",
    }


@pytest.mark.asyncio
async def test_cohort_detail_404_and_auth(client, group_universe, admin_headers) -> None:
    r = await client.get(
        "/api/v1/admin/cohorts/GRP-DOES-NOT-EXIST", headers=admin_headers
    )
    assert r.status_code == 404

    # Unauthenticated reads are rejected.
    r = await client.get(f"/api/v1/admin/cohorts/{GROUP_CODE}")
    assert r.status_code == 401
