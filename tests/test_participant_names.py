"""Restricted master-roster names (PRV-02) — the participant display_name.

Server-side only, everywhere the guarantee matters:
  - admin create / list / detail / patch carry the name (auth'd staff),
  - bulk import accepts an optional full_name / display_name column,
  - the DEVICE ROSTER MANIFEST carries it for the facilitator's
    roll-call register (encrypted at rest on device — the register must
    show who is who; still NEVER in exports/analytics/audit),
  - the WFP/M&E participants export stays codes-only,
  - the audit trail records touched field names, never the name value.
"""
from __future__ import annotations

import io

import pytest
import pytest_asyncio
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_admin_token,
    create_device_token,
)
from app.models import (
    AuditLog,
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    TabletDevice,
)
from tests.test_roster_manifest import TEST_DEVICE_ID

ADMIN = {"authorization": "Bearer " + create_admin_token("admin@test.org", ROLE_ADMIN)}
READONLY = {
    "authorization": "Bearer " + create_admin_token("me@test.org", ROLE_ME_READONLY)
}
DEVICE = {"authorization": "Bearer " + create_device_token(TEST_DEVICE_ID)}

COMM_CODE = "COM-NAM-01"
GROUP_CODE = "GRP-NAM-01"
PART_CODE = "GRP-NAM-01-P01"


@pytest_asyncio.fixture
async def roster_with_group(session_maker: async_sessionmaker[AsyncSession]) -> None:
    """Device → facilitator (current) → cohort — the manifest scope."""
    async with session_maker() as session:
        # conftest seeds TEST_DEVICE_ID for the isolated suite already.
        if await session.get(TabletDevice, TEST_DEVICE_ID) is None:
            session.add(
                TabletDevice(
                    tablet_device_id=TEST_DEVICE_ID, device_profile="FACILITATOR"
                )
            )
            await session.flush()
        community = Community(community_code=COMM_CODE, display_name="Name Test")
        session.add(community)
        await session.flush()
        facilitator = Facilitator(
            facilitator_code="FAC-NAM-01",
            display_name="Name Test Facilitator",
            device_id=TEST_DEVICE_ID,
        )
        cohort = Cohort(
            group_code=GROUP_CODE,
            community_id=community.id,
            audience="MIL",
            cohort_name="Name test group",
            roster_size=1,
        )
        session.add(facilitator)
        session.add(cohort)
        await session.flush()
        session.add(
            FacilitatorAssignment(
                facilitator_id=facilitator.id,
                cohort_id=cohort.id,
                valid_from="2027-01-02",
                is_current=True,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_create_patch_and_read_carry_name(
    client, roster_with_group, session_maker
) -> None:
    r = await client.post(
        "/api/v1/admin/participants",
        headers=ADMIN,
        json={
            "participant_code": PART_CODE,
            "group_code": GROUP_CODE,
            "display_name": "Nalamon Lenguroi",
            "preferred_language": "samburu",
            "status": "active",
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["display_name"] == "Nalamon Lenguroi"
    assert body["cohort_code"] == GROUP_CODE

    # List + detail surfaces (both roles).
    listed = await client.get("/api/v1/admin/participants", headers=ADMIN)
    assert any(
        p["display_name"] == "Nalamon Lenguroi"
        for p in listed.json()
        if p["participant_code"] == PART_CODE
    )
    detail = await client.get(
        "/api/v1/admin/participants/" + PART_CODE, headers=READONLY
    )
    assert detail.status_code == 200
    assert detail.json()["participant"]["display_name"] == "Nalamon Lenguroi"

    # Patch: rename, then clear with an explicit null.
    r = await client.patch(
        "/api/v1/admin/participants/" + PART_CODE,
        headers=ADMIN,
        json={"display_name": "Nalamon Lenguroi Lelesho"},
    )
    assert r.status_code == 200
    assert r.json()["display_name"] == "Nalamon Lenguroi Lelesho"

    r = await client.patch(
        "/api/v1/admin/participants/" + PART_CODE,
        headers=ADMIN,
        json={"display_name": None},
    )
    assert r.status_code == 200
    assert r.json()["display_name"] is None

    # Audit rows exist for the patches but NEVER carry the name value.
    async with session_maker() as s:
        rows = (
            await s.scalars(
                select(AuditLog)
                .where(AuditLog.target == PART_CODE)
                .order_by(AuditLog.occurred_at_utc)
            )
        ).all()
        actions = [a.action for a in rows]
        assert "PARTICIPANT_CREATED" in actions
        assert actions.count("PARTICIPANT_UPDATED") >= 2
        for a in rows:
            blob = str(a.detail)
            assert "Nalamon" not in blob, "audit trail must never carry names"


@pytest.mark.asyncio
async def test_participant_search_matches_code_and_name(
    client, roster_with_group
) -> None:
    """GET /admin/participants?q= searches the CODE and the roster NAME."""
    await client.post(
        "/api/v1/admin/participants",
        headers=ADMIN,
        json={
            "participant_code": "GRP-NAM-01-P01",
            "group_code": GROUP_CODE,
            "display_name": "Nalamon Lenguroi",
            "status": "active",
        },
    )

    by_name = await client.get(
        "/api/v1/admin/participants",
        params={"q": "lenguroi"},
        headers=ADMIN,
    )
    assert by_name.status_code == 200
    codes = [p["participant_code"] for p in by_name.json()]
    assert codes == ["GRP-NAM-01-P01"]

    by_partial_name = await client.get(
        "/api/v1/admin/participants",
        params={"q": "nalamon"},
        headers=ADMIN,
    )
    assert [p["participant_code"] for p in by_partial_name.json()] == [
        "GRP-NAM-01-P01"
    ]

    by_code = await client.get(
        "/api/v1/admin/participants",
        params={"q": "NAM-01-P01"},
        headers=ADMIN,
    )
    assert [p["participant_code"] for p in by_code.json()] == ["GRP-NAM-01-P01"]

    no_match = await client.get(
        "/api/v1/admin/participants",
        params={"q": "zebra"},
        headers=ADMIN,
    )
    assert no_match.json() == []


@pytest.mark.asyncio
async def test_manifest_carries_roll_call_name_exports_stay_codes_only(
    client, roster_with_group
) -> None:
    await client.post(
        "/api/v1/admin/participants",
        headers=ADMIN,
        json={
            "participant_code": PART_CODE,
            "group_code": GROUP_CODE,
            "display_name": "Nalamon Lenguroi",
            "status": "active",
        },
    )

    # The device manifest: the register roll-call reads the roster name;
    r = await client.get("/api/v1/roster/manifest", headers=DEVICE)
    assert r.status_code == 200
    manifest = r.json()
    assert manifest["changed"] is True
    mine = [
        p for p in manifest["participants"] if p["participant_code"] == PART_CODE
    ]
    assert mine, "participant must reach the device manifest"
    participant = mine[0]
    assert set(participant) == {
        "participant_code",
        "group_code",
        "display_label",
        "display_name",
        "pin",
        "ivr_linked",
        "active",
    }
    assert participant["display_label"] == "Participant 01"  # code-derived
    # The register roll-call reads the roster name (facilitator device).
    assert participant["display_name"] == "Nalamon Lenguroi"
    # IVR linkage reflects the admin's truth (consent + captured hash).
    assert participant["ivr_linked"] is False

    # The WFP/M&E participants export stays codes-only.
    r = await client.get("/api/v1/admin/participants/export.xlsx", headers=ADMIN)
    assert r.status_code == 200
    sheet = load_workbook(io.BytesIO(r.content)).active
    # The workbook opens with a title/notes banner; the column header row
    # is the first row that contains "Participant code".
    header_row = next(
        row for row in sheet.iter_rows(max_row=6) if "Participant code" in [c.value for c in row]
    )
    headers = [c.value for c in header_row]
    assert not any(
        h and "name" in str(h).lower() for h in headers
    ), "participants export must stay codes-only (§04)"


@pytest.mark.asyncio
async def test_bulk_import_accepts_roster_name(
    client, roster_with_group, session_maker
) -> None:
    csv = (
        "participant_code,community,group,audience,language,status,full_name\n"
        f"{PART_CODE},{COMM_CODE},{GROUP_CODE},MIL,samburu,active,Nalamon Lenguroi\n"
    )
    r = await client.post(
        "/api/v1/admin/participants/bulk",
        headers=ADMIN,
        json={"csv": csv},
    )
    assert r.status_code == 201, r.text
    assert r.json()["created_count"] == 1

    async with session_maker() as s:
        row = await s.scalar(
            select(Participant).where(Participant.participant_code == PART_CODE)
        )
        assert row is not None
        assert row.display_name == "Nalamon Lenguroi"

    # Re-import updates the name in place (upsert key).
    csv2 = (
        "participant_code,community,group,audience,language,status,full_name\n"
        f"{PART_CODE},{COMM_CODE},{GROUP_CODE},MIL,samburu,active,Revised Name\n"
    )
    r = await client.post(
        "/api/v1/admin/participants/bulk",
        headers=ADMIN,
        json={"csv": csv2},
    )
    assert r.status_code == 201
    assert r.json()["rows"][0]["status"] == "updated"
    async with session_maker() as s:
        row = await s.scalar(
            select(Participant).where(Participant.participant_code == PART_CODE)
        )
        assert row.display_name == "Revised Name"
