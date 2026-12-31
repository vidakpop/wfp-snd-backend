"""Admin roster writes — facilitator/community/cohort/assignment creation.

Runs on the isolated per-test database (conftest): creation tests never
touch the real Neon universe.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import Community, Facilitator, FacilitatorAssignment, TabletDevice

FAC_CODE = "FAC-TST-001"
FAC_CODE_2 = "FAC-TST-002"
COMM_CODE = "COM-TST-001"
COHORT_CODE = "GRP-TST-001"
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
async def seeded_universe(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """One device, one facilitator, one community — the cohort tests build on."""
    async with session_maker() as session:
        session.add(
            TabletDevice(
                tablet_device_id=DEVICE_ID,
                device_profile="FACILITATOR",
                revoked=False,
            )
        )
        session.add(Facilitator(facilitator_code=FAC_CODE, display_name="First Fac"))
        session.add(
            Community(
                community_code=COMM_CODE,
                display_name="Test Community",
                subcounty="Samburu Central",
            )
        )
        await session.commit()


# ---------------------------------------------------------- facilitators ----


@pytest.mark.asyncio
async def test_create_facilitator(client, seeded_universe, admin_headers) -> None:
    r = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={
            "facilitator_code": FAC_CODE_2,
            "display_name": "Jane Doe",
            "languages": "samburu, sw",
            "status": "active",
            "device_id": DEVICE_ID,
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["facilitator_code"] == FAC_CODE_2
    assert body["languages"] == ["samburu", "sw"]
    assert body["device_id"] == DEVICE_ID
    assert body["cohort_codes"] == []

    # Appears in the roster listing.
    roster = (await client.get("/api/v1/admin/facilitators", headers=admin_headers)).json()
    assert any(f["facilitator_code"] == FAC_CODE_2 for f in roster)


@pytest.mark.asyncio
async def test_create_facilitator_duplicate_409(
    client, seeded_universe, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_CODE, "display_name": "Dup"},
    )
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_create_facilitator_unknown_device_404(
    client, seeded_universe, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={
            "facilitator_code": FAC_CODE_2,
            "display_name": "Jane",
            "device_id": "TAB-NOPE",
        },
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_create_facilitator_bad_code_422(
    client, seeded_universe, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": "bad code!", "display_name": "Jane"},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_roster_writes_refuse_me_readonly(
    client, seeded_universe, me_headers
) -> None:
    for url, payload in (
        ("/api/v1/admin/facilitators", {"facilitator_code": FAC_CODE_2, "display_name": "X"}),
        ("/api/v1/admin/communities", {"community_code": "COM-TST-002", "display_name": "X"}),
        (
            f"/api/v1/admin/communities/{COMM_CODE}/cohorts",
            {"group_code": COHORT_CODE, "audience": "MIL", "cohort_name": "X"},
        ),
        (
            f"/api/v1/admin/cohorts/{COHORT_CODE}/facilitators",
            {"facilitator_code": FAC_CODE, "valid_from": "2027-01-04"},
        ),
    ):
        r = await client.post(url, headers=me_headers, json=payload)
        assert r.status_code == 403, url


# ---------------------------------------------------------- communities ----


@pytest.mark.asyncio
async def test_create_community(client, seeded_universe, admin_headers) -> None:
    r = await client.post(
        "/api/v1/admin/communities",
        headers=admin_headers,
        json={
            "community_code": "COM-TST-002",
            "display_name": "New Community",
            "subcounty": "Samburu East",
            "ward": "Waso",
            "default_language": "samburu",
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["community_code"] == "COM-TST-002"
    assert body["subcounty"] == "Samburu East"
    assert body["active"] is True

    dup = await client.post(
        "/api/v1/admin/communities",
        headers=admin_headers,
        json={"community_code": "COM-TST-002", "display_name": "Dup"},
    )
    assert dup.status_code == 409


# --------------------------------------------------------------- cohorts ----


@pytest.mark.asyncio
async def test_create_cohort_with_initial_assignment(
    client, session_maker, seeded_universe, admin_headers
) -> None:
    r = await client.post(
        f"/api/v1/admin/communities/{COMM_CODE}/cohorts",
        headers=admin_headers,
        json={
            "group_code": COHORT_CODE,
            "audience": "MIL",
            "cohort_name": "Test MIL cohort",
            "start_date": "2027-01-04",
            "target_module": "MIL01",
            "meeting_schedule": "Fridays",
            "roster_size": 18,
            "facilitator_code": FAC_CODE,
            "valid_from": "2027-01-04",
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["group_code"] == COHORT_CODE
    assert body["audience"] == "MIL"
    assert body["roster_size"] == 18
    assert body["participant_count"] == 0  # no roster rows yet — honest size
    assert len(body["assignments"]) == 1
    assert body["assignments"][0]["facilitator_code"] == FAC_CODE
    assert body["assignments"][0]["is_current"] is True
    assert body["assignments"][0]["cohort_code"] == COHORT_CODE


@pytest.mark.asyncio
async def test_create_cohort_unknown_community_404(
    client, seeded_universe, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/communities/COM-NOPE/cohorts",
        headers=admin_headers,
        json={"group_code": COHORT_CODE, "audience": "MIL", "cohort_name": "X"},
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_assign_facilitator_replaces_with_history(
    client, session_maker, seeded_universe, admin_headers
) -> None:
    # The replacement facilitator must exist first.
    created = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_CODE_2, "display_name": "Second Fac"},
    )
    assert created.status_code == 201

    # Cohort with an initial facilitator.
    await client.post(
        f"/api/v1/admin/communities/{COMM_CODE}/cohorts",
        headers=admin_headers,
        json={
            "group_code": COHORT_CODE,
            "audience": "PBW",
            "cohort_name": "Test PBW cohort",
            "facilitator_code": FAC_CODE,
            "valid_from": "2027-01-04",
        },
    )
    # Assign a second facilitator — the first must close, not vanish.
    r = await client.post(
        f"/api/v1/admin/cohorts/{COHORT_CODE}/facilitators",
        headers=admin_headers,
        json={
            "facilitator_code": FAC_CODE_2,
            "valid_from": "2027-02-01",
            "note": "Replacement during leave",
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["facilitator_code"] == FAC_CODE_2
    assert body["is_current"] is True

    async with session_maker() as session:
        rows = (
            await session.scalars(
                select(FacilitatorAssignment).order_by(
                    FacilitatorAssignment.valid_from
                )
            )
        ).all()
        assert len(rows) == 2
        first, second = rows
        assert first.is_current is False
        assert first.valid_to == "2027-02-01"  # closed at the handover date
        assert second.is_current is True
        assert second.note == "Replacement during leave"


@pytest.mark.asyncio
async def test_assign_unknown_cohort_404(
    client, seeded_universe, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/cohorts/GRP-NOPE/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_CODE, "valid_from": "2027-01-04"},
    )
    assert r.status_code == 404
