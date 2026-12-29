"""Community edit/archive, device assignment, bulk CSV imports.

Isolated per-test database (conftest) — no Neon mutation.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import Cohort, Community, Facilitator, Participant, TabletDevice

COMM = "COM-TST-001"
COHORT = "GRP-TST-001"
DEVICE = "TAB-TST-001"
FAC = "FAC-TST-001"
PART = "PBW-TST-0001"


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
async def seeded(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as session:
        community = Community(
            community_code=COMM, display_name="Test Community", subcounty="Samburu Central"
        )
        session.add(community)
        await session.flush()
        session.add(
            Cohort(
                group_code=COHORT,
                community_id=community.id,
                audience="PBW",
                cohort_name="Test PBW cohort",
            )
        )
        session.add(
            TabletDevice(
                tablet_device_id=DEVICE, device_profile="FACILITATOR", revoked=False
            )
        )
        session.add(Facilitator(facilitator_code=FAC, display_name="First Fac"))
        await session.commit()


# --------------------------------------------------------- community patch --


@pytest.mark.asyncio
async def test_patch_community_edit_and_archive(
    client, seeded, admin_headers
) -> None:
    r = await client.patch(
        f"/api/v1/admin/communities/{COMM}",
        headers=admin_headers,
        json={"display_name": "Renamed Community", "ward": "Maralal"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["display_name"] == "Renamed Community"
    assert body["ward"] == "Maralal"

    r = await client.patch(
        f"/api/v1/admin/communities/{COMM}",
        headers=admin_headers,
        json={"active": False},
    )
    assert r.status_code == 200
    assert r.json()["active"] is False

    # Restore for later assertions
    await client.patch(
        f"/api/v1/admin/communities/{COMM}", headers=admin_headers, json={"active": True}
    )


@pytest.mark.asyncio
async def test_patch_community_unknown_404(client, admin_headers) -> None:
    r = await client.patch(
        "/api/v1/admin/communities/COM-NOPE", headers=admin_headers, json={"ward": "X"}
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_patch_requires_a_field(client, seeded, admin_headers) -> None:
    r = await client.patch(
        f"/api/v1/admin/communities/{COMM}", headers=admin_headers, json={}
    )
    assert r.status_code == 422


# ------------------------------------------------------ device assignment ---


@pytest.mark.asyncio
async def test_assign_device_to_community_and_cohort(
    client, seeded, admin_headers
) -> None:
    r = await client.post(
        f"/api/v1/admin/devices/{DEVICE}/assignment",
        headers=admin_headers,
        json={"community_code": COMM, "group_code": COHORT},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["community_code"] == COMM
    assert body["group_cohort_id"] == COHORT


@pytest.mark.asyncio
async def test_assign_device_cohort_mismatch_422(
    client, session_maker, seeded, admin_headers
) -> None:
    async with session_maker() as session:
        other = Community(
            community_code="COM-TST-002", display_name="Other Community"
        )
        session.add(other)
        await session.commit()
    r = await client.post(
        f"/api/v1/admin/devices/{DEVICE}/assignment",
        headers=admin_headers,
        json={"community_code": "COM-TST-002", "group_code": COHORT},
    )
    assert r.status_code == 422


# ----------------------------------------------------------- bulk imports ---


FAC_HEADER = (
    "facilitator_id,staff_reference,community_id,group_id,"
    "languages,device_id,status,valid_from"
)
FAC_CSV = "\n".join(
    [
        FAC_HEADER,
        f"FAC-TST-010,OLM-SMB-110,{COMM},{COHORT},samburu;sw,,active,2027-01-04",
        f"FAC-TST-011,OLM-SMB-111,{COMM},GRP-NOPE,samburu,,active,2027-01-04",
        f"FAC-TST-001,OLM-SMB-112,{COMM},{COHORT},samburu,,active,2027-01-04",
    ]
)


@pytest.mark.asyncio
async def test_bulk_facilitators_per_row_results(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/facilitators/bulk",
        headers=admin_headers,
        json={"csv": FAC_CSV},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["created_count"] == 1
    assert body["error_count"] == 2
    statuses = {row["row"]: row["status"] for row in body["rows"]}
    assert statuses[2] == "created"
    assert statuses[3] == "error"  # unknown group
    assert statuses[4] == "error"  # duplicate FAC-TST-001

    async with session_maker() as session:
        created = await session.scalar(
            select(Facilitator).where(Facilitator.facilitator_code == "FAC-TST-010")
        )
        assert created is not None
        assert created.display_name == "OLM-SMB-110"  # staff_reference fallback
        assert created.languages == "samburu,sw"  # ';' normalised to ','


@pytest.mark.asyncio
async def test_bulk_missing_columns_422(client, seeded, admin_headers) -> None:
    r = await client.post(
        "/api/v1/admin/facilitators/bulk",
        headers=admin_headers,
        json={"csv": "facilitator_id,status\nFAC-1,active"},
    )
    assert r.status_code == 422


PART_HEADER = (
    "participant_code,community,group,audience,language,"
    "status,ivr_phone,internal_reference"
)
PART_CSV = "\n".join(
    [
        PART_HEADER,
        f"PBW-TST-0002,Test Community,{COHORT},PBW,samburu,active,"
        "+254 712 000 002,REF-002",
        f"PBW-TST-0003,Test Community,{COHORT},MIL,samburu,active,,REF-003",
    ]
)


@pytest.mark.asyncio
async def test_bulk_participants_audience_mismatch(
    client, seeded, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/participants/bulk",
        headers=admin_headers,
        json={"csv": PART_CSV},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["created_count"] == 1
    assert body["rows"][0]["status"] == "created"
    assert body["rows"][1]["status"] == "error"
    assert "does not match the cohort audience" in body["rows"][1]["error"]


@pytest.mark.asyncio
async def test_bulk_participant_phone_hashed_no_consent(
    client, session_maker, seeded, admin_headers
) -> None:
    await client.post(
        "/api/v1/admin/participants/bulk", headers=admin_headers, json={"csv": PART_CSV}
    )
    async with session_maker() as session:
        participant = await session.scalar(
            select(Participant).where(
                Participant.participant_code == "PBW-TST-0002"
            )
        )
        assert participant is not None
        assert participant.msisdn_hash is not None
        assert len(participant.msisdn_hash) == 64  # sha256 hex
        assert "+254" not in participant.msisdn_hash
        assert participant.ivr_opt_in is False  # consent separate (§04)
        assert participant.internal_reference == "REF-002"


@pytest.mark.asyncio
async def test_bulk_participants_reimport_upserts(
    client, seeded, admin_headers
) -> None:
    """Re-importing the same file updates in place — zero duplicates."""
    first = await client.post(
        "/api/v1/admin/participants/bulk", headers=admin_headers, json={"csv": PART_CSV}
    )
    assert first.status_code == 201
    second = await client.post(
        "/api/v1/admin/participants/bulk", headers=admin_headers, json={"csv": PART_CSV}
    )
    assert second.status_code == 201
    body = second.json()
    assert body["created_count"] == 1  # one row updated in place
    assert body["error_count"] == 1  # the audience-mismatch row still errors
    statuses = [row["status"] for row in body["rows"]]
    assert statuses == ["updated", "error"]


@pytest.mark.asyncio
async def test_bulk_participants_pin_column_rejected(
    client, seeded, admin_headers
) -> None:
    csv_with_pin = (
        "participant_code,community,group,audience,language,status,pin\n"
        f"PBW-TST-0004,Test Community,{COHORT},PBW,samburu,active,1234\n"
    )
    r = await client.post(
        "/api/v1/admin/participants/bulk",
        headers=admin_headers,
        json={"csv": csv_with_pin},
    )
    assert r.status_code == 422
    assert "prohibited" in r.json()["detail"]


@pytest.mark.asyncio
async def test_edits_and_bulk_refuse_me_readonly(
    client, seeded, me_headers
) -> None:
    r = await client.patch(
        f"/api/v1/admin/communities/{COMM}", headers=me_headers, json={"ward": "X"}
    )
    assert r.status_code == 403
    r = await client.post(
        f"/api/v1/admin/devices/{DEVICE}/assignment",
        headers=me_headers,
        json={"community_code": COMM},
    )
    assert r.status_code == 403
    r = await client.post(
        "/api/v1/admin/facilitators/bulk", headers=me_headers, json={"csv": FAC_CSV}
    )
    assert r.status_code == 403
    r = await client.post(
        "/api/v1/admin/participants/bulk", headers=me_headers, json={"csv": PART_CSV}
    )
    assert r.status_code == 403
