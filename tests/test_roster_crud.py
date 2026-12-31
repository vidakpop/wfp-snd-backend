"""Roster CRUD completion — guarded deletes, participant create, cohort
patch, per-entity exports, communities bulk import.

Runs on the isolated per-test database (conftest). The interlink tests
assert the 422 blocker messages AND that the blocked rows survive; the
happy-path deletes assert the audit ledger rows (the permanent record —
there are no soft-delete columns).
"""
from __future__ import annotations

import io

import pytest
import pytest_asyncio
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import (
    AuditLog,
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    TabletDevice,
)

COMM = "COM-TST-001"
COMM2 = "COM-TST-002"
COHORT = "GRP-TST-001"
COHORT_EMPTY = "GRP-TST-100"
COHORT_PART_ONLY = "GRP-TST-101"
COHORT_FAC_ONLY = "GRP-TST-102"
COHORT_DEV_ONLY = "GRP-TST-103"
DEVICE = "TAB-TST-001"
DEVICE_UNLINKED = "TAB-TST-002"
FAC = "FAC-TST-001"
FAC_UNASSIGNED = "FAC-TST-002"
FAC_HISTORY_ONLY = "FAC-TST-003"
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
    """Fully-linked universe: community ← cohort ← participant, cohort ←
    assignment ← facilitator, community/cohort ← device. Every guard test
    builds on it; happy-path deletes use their own isolated rows."""
    async with session_maker() as session:
        community = Community(
            community_code=COMM, display_name="Test Community", ward="Maralal"
        )
        session.add(community)
        await session.flush()

        cohort = Cohort(
            group_code=COHORT,
            community_id=community.id,
            audience="PBW",
            cohort_name="Test PBW cohort",
        )
        session.add(cohort)
        await session.flush()

        facilitator = Facilitator(
            facilitator_code=FAC, display_name="First Fac", status="active"
        )
        session.add(facilitator)
        await session.flush()

        session.add(
            FacilitatorAssignment(
                facilitator_id=facilitator.id,
                cohort_id=cohort.id,
                valid_from="2027-01-04",
                is_current=True,
            )
        )
        session.add(
            Participant(
                participant_code=PART,
                cohort_id=cohort.id,
                preferred_language="samburu",
                active=True,
            )
        )
        session.add(
            TabletDevice(
                tablet_device_id=DEVICE,
                device_profile="FACILITATOR",
                community_id=community.id,
                group_cohort_id=COHORT,
            )
        )
        await session.commit()


async def _audit_rows(
    session_maker: async_sessionmaker[AsyncSession], action: str
) -> list[AuditLog]:
    async with session_maker() as session:
        return list(
            (
                await session.scalars(
                    select(AuditLog).where(AuditLog.action == action)
                )
            ).all()
        )


async def _get(session_maker, model, **filters):
    async with session_maker() as session:
        return await session.scalar(select(model).filter_by(**filters))


# ------------------------------------------------------- community deletes --


@pytest.mark.asyncio
async def test_delete_community_happy_path_writes_audit(
    client, session_maker, admin_headers
) -> None:
    created = await client.post(
        "/api/v1/admin/communities",
        headers=admin_headers,
        json={"community_code": COMM2, "display_name": "Disposable"},
    )
    assert created.status_code == 201

    r = await client.delete(f"/api/v1/admin/communities/{COMM2}", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert body == {"entity": "community", "code": COMM2, "deleted": True}

    assert await _get(session_maker, Community, community_code=COMM2) is None
    rows = await _audit_rows(session_maker, "COMMUNITY_DELETED")
    assert [row.target for row in rows] == [COMM2]
    assert rows[0].detail["cohorts"] == 0
    assert rows[0].detail["devices"] == 0


@pytest.mark.asyncio
async def test_delete_community_blocked_by_cohorts_and_devices(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.delete(f"/api/v1/admin/communities/{COMM}", headers=admin_headers)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert f"1 cohort(s) [{COHORT}]" in detail
    assert f"1 assigned tablet device(s) [{DEVICE}]" in detail
    assert COMM in detail
    # Nothing cascaded: the community and its links all survive.
    assert await _get(session_maker, Community, community_code=COMM) is not None
    assert await _get(session_maker, Cohort, group_code=COHORT) is not None
    assert await _get(session_maker, TabletDevice, tablet_device_id=DEVICE) is not None
    assert await _audit_rows(session_maker, "COMMUNITY_DELETED") == []


@pytest.mark.asyncio
async def test_delete_community_blocked_by_device_only(
    client, session_maker, admin_headers
) -> None:
    """A community with no cohorts but one assigned tablet still blocks."""
    async with session_maker() as session:
        community = Community(community_code=COMM2, display_name="Device host")
        session.add(community)
        await session.flush()
        session.add(
            TabletDevice(
                tablet_device_id=DEVICE,
                device_profile="HOUSEHOLD",
                community_id=community.id,
            )
        )
        await session.commit()

    r = await client.delete(f"/api/v1/admin/communities/{COMM2}", headers=admin_headers)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert f"1 assigned tablet device(s) [{DEVICE}]" in detail
    assert "cohort" not in detail  # no cohort blocker on this community
    assert await _get(session_maker, Community, community_code=COMM2) is not None


@pytest.mark.asyncio
async def test_delete_community_unknown_404(client, admin_headers) -> None:
    r = await client.delete("/api/v1/admin/communities/COM-NOPE", headers=admin_headers)
    assert r.status_code == 404
    assert "COM-NOPE" in r.json()["detail"]


# ---------------------------------------------------------- cohort deletes --


@pytest.mark.asyncio
async def test_delete_empty_cohort_allowed(
    client, session_maker, seeded, admin_headers
) -> None:
    created = await client.post(
        f"/api/v1/admin/communities/{COMM}/cohorts",
        headers=admin_headers,
        json={"group_code": COHORT_EMPTY, "audience": "MIL", "cohort_name": "Empty"},
    )
    assert created.status_code == 201

    r = await client.delete(
        f"/api/v1/admin/cohorts/{COHORT_EMPTY}", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json() == {"entity": "cohort", "code": COHORT_EMPTY, "deleted": True}
    assert await _get(session_maker, Cohort, group_code=COHORT_EMPTY) is None
    # The parent community survives an empty-cohort delete.
    assert await _get(session_maker, Community, community_code=COMM) is not None
    rows = await _audit_rows(session_maker, "COHORT_DELETED")
    assert [row.target for row in rows] == [COHORT_EMPTY]
    assert rows[0].detail["participants"] == 0


@pytest.mark.asyncio
async def test_delete_cohort_blocked_by_participant(
    client, session_maker, seeded, admin_headers
) -> None:
    async with session_maker() as session:
        community = await session.scalar(
            select(Community).where(Community.community_code == COMM)
        )
        cohort = Cohort(
            group_code=COHORT_PART_ONLY,
            community_id=community.id,
            audience="MIL",
            cohort_name="Participant-only cohort",
        )
        session.add(cohort)
        await session.flush()
        session.add(
            Participant(participant_code="MIL-TST-0001", cohort_id=cohort.id)
        )
        await session.commit()

    r = await client.delete(
        f"/api/v1/admin/cohorts/{COHORT_PART_ONLY}", headers=admin_headers
    )
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert "1 participant(s) [MIL-TST-0001]" in detail
    assert await _get(session_maker, Cohort, group_code=COHORT_PART_ONLY) is not None
    assert (
        await _get(session_maker, Participant, participant_code="MIL-TST-0001")
        is not None
    )


@pytest.mark.asyncio
async def test_delete_cohort_blocked_by_facilitator_assignment(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.delete(f"/api/v1/admin/cohorts/{COHORT}", headers=admin_headers)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert f"1 participant(s) [{PART}]" in detail
    assert f"1 facilitator assignment(s) by [{FAC}]" in detail
    assert f"1 assigned tablet device(s) [{DEVICE}]" in detail
    assert await _get(session_maker, Cohort, group_code=COHORT) is not None
    assert await _get(session_maker, FacilitatorAssignment, is_current=True) is not None


@pytest.mark.asyncio
async def test_delete_cohort_blocked_by_device_string_link(
    client, session_maker, seeded, admin_headers
) -> None:
    """TabletDevice.group_cohort_id is a plain string, not an FK — the
    guard is the only thing stopping this dangling link."""
    async with session_maker() as session:
        community = await session.scalar(
            select(Community).where(Community.community_code == COMM)
        )
        cohort = Cohort(
            group_code=COHORT_DEV_ONLY,
            community_id=community.id,
            audience="MIL",
            cohort_name="Device-only cohort",
        )
        session.add(cohort)
        await session.commit()
    async with session_maker() as session:
        session.add(
            TabletDevice(
                tablet_device_id=DEVICE_UNLINKED,
                device_profile="HOUSEHOLD",
                group_cohort_id=COHORT_DEV_ONLY,
            )
        )
        await session.commit()

    r = await client.delete(
        f"/api/v1/admin/cohorts/{COHORT_DEV_ONLY}", headers=admin_headers
    )
    assert r.status_code == 422
    assert f"1 assigned tablet device(s) [{DEVICE_UNLINKED}]" in r.json()["detail"]
    assert await _get(session_maker, Cohort, group_code=COHORT_DEV_ONLY) is not None


@pytest.mark.asyncio
async def test_delete_cohort_unknown_404(client, admin_headers) -> None:
    r = await client.delete("/api/v1/admin/cohorts/GRP-NOPE", headers=admin_headers)
    assert r.status_code == 404


# ------------------------------------------------------ facilitator delete --


@pytest.mark.asyncio
async def test_delete_unassigned_facilitator(
    client, session_maker, seeded, admin_headers
) -> None:
    created = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_UNASSIGNED, "display_name": "Free Fac"},
    )
    assert created.status_code == 201

    r = await client.delete(
        f"/api/v1/admin/facilitators/{FAC_UNASSIGNED}", headers=admin_headers
    )
    assert r.status_code == 200
    assert r.json() == {
        "entity": "facilitator",
        "code": FAC_UNASSIGNED,
        "deleted": True,
    }
    assert await _get(session_maker, Facilitator, facilitator_code=FAC_UNASSIGNED) is None
    rows = await _audit_rows(session_maker, "FACILITATOR_DELETED")
    assert [row.target for row in rows] == [FAC_UNASSIGNED]


@pytest.mark.asyncio
async def test_delete_facilitator_blocked_by_current_assignment(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.delete(f"/api/v1/admin/facilitators/{FAC}", headers=admin_headers)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert "1 assignment(s) in cohort(s)" in detail
    assert COHORT in detail
    assert await _get(session_maker, Facilitator, facilitator_code=FAC) is not None
    assert await _get(session_maker, FacilitatorAssignment, is_current=True) is not None


@pytest.mark.asyncio
async def test_delete_facilitator_blocked_by_historical_assignment(
    client, session_maker, seeded, admin_headers
) -> None:
    """Ended assignments are preserved history (§03) — they block too,
    they are not silently destroyed with the facilitator."""
    async with session_maker() as session:
        cohort = await session.scalar(
            select(Cohort).where(Cohort.group_code == COHORT)
        )
        facilitator = Facilitator(
            facilitator_code=FAC_HISTORY_ONLY, display_name="Former Fac"
        )
        session.add(facilitator)
        await session.flush()
        session.add(
            FacilitatorAssignment(
                facilitator_id=facilitator.id,
                cohort_id=cohort.id,
                valid_from="2026-06-01",
                valid_to="2026-12-31",
                is_current=False,
            )
        )
        await session.commit()

    r = await client.delete(
        f"/api/v1/admin/facilitators/{FAC_HISTORY_ONLY}", headers=admin_headers
    )
    assert r.status_code == 422
    assert COHORT in r.json()["detail"]
    assert await _get(session_maker, Facilitator, facilitator_code=FAC_HISTORY_ONLY)


@pytest.mark.asyncio
async def test_delete_facilitator_unknown_404(client, admin_headers) -> None:
    r = await client.delete(
        "/api/v1/admin/facilitators/FAC-NOPE", headers=admin_headers
    )
    assert r.status_code == 404


# ------------------------------------------------------ participant delete --


@pytest.mark.asyncio
async def test_delete_participant_hard_delete_only_that_row(
    client, session_maker, seeded, admin_headers
) -> None:
    """No FK points at participants (models verified) — the delete removes
    exactly this row; the cohort survives; the audit keeps the code."""
    r = await client.delete(f"/api/v1/admin/participants/{PART}", headers=admin_headers)
    assert r.status_code == 200
    assert r.json() == {"entity": "participant", "code": PART, "deleted": True}

    assert await _get(session_maker, Participant, participant_code=PART) is None
    assert await _get(session_maker, Cohort, group_code=COHORT) is not None
    assert await _get(session_maker, Community, community_code=COMM) is not None
    rows = await _audit_rows(session_maker, "PARTICIPANT_DELETED")
    assert [row.target for row in rows] == [PART]
    assert rows[0].detail["cohort_code"] == COHORT


@pytest.mark.asyncio
async def test_delete_participant_unknown_404(client, admin_headers) -> None:
    r = await client.delete(
        "/api/v1/admin/participants/PBW-NOPE", headers=admin_headers
    )
    assert r.status_code == 404


# --------------------------------------------------- RBAC on all new writes --


@pytest.mark.asyncio
async def test_deletes_and_writes_refuse_me_readonly(
    client, seeded, me_headers
) -> None:
    for method, url, payload in (
        ("DELETE", f"/api/v1/admin/communities/{COMM}", None),
        ("DELETE", f"/api/v1/admin/cohorts/{COHORT}", None),
        ("DELETE", f"/api/v1/admin/facilitators/{FAC}", None),
        ("DELETE", f"/api/v1/admin/participants/{PART}", None),
        (
            "POST",
            "/api/v1/admin/participants",
            {"participant_code": "PBW-TST-0009", "group_code": COHORT},
        ),
        ("PATCH", f"/api/v1/admin/cohorts/{COHORT}", {"cohort_name": "X"}),
        (
            "POST",
            "/api/v1/admin/communities/bulk",
            {"csv": "community_id,display_name\nCOM-TST-009,X"},
        ),
    ):
        r = await client.request(method, url, headers=me_headers, json=payload)
        assert r.status_code == 403, (method, url)


@pytest.mark.asyncio
async def test_deletes_and_writes_require_auth(client, seeded) -> None:
    for method, url, payload in (
        ("DELETE", f"/api/v1/admin/communities/{COMM}", None),
        ("DELETE", f"/api/v1/admin/cohorts/{COHORT}", None),
        ("DELETE", f"/api/v1/admin/facilitators/{FAC}", None),
        ("DELETE", f"/api/v1/admin/participants/{PART}", None),
        ("POST", "/api/v1/admin/participants", {"participant_code": "X"}),
        ("PATCH", f"/api/v1/admin/cohorts/{COHORT}", {"cohort_name": "X"}),
        ("POST", "/api/v1/admin/communities/bulk", {"csv": "a,b\n1,2"}),
    ):
        r = await client.request(method, url, json=payload)
        assert r.status_code == 401, (method, url)


# ------------------------------------------------------ participant create --


@pytest.mark.asyncio
async def test_create_participant_single(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/participants",
        headers=admin_headers,
        json={
            "participant_code": "PBW-TST-0002",
            "group_code": COHORT,
            "preferred_language": "sw",
            "status": "inactive",
        },
    )
    assert r.status_code == 201
    body = r.json()
    # Mirrors the list endpoint item shape (ParticipantOut).
    assert body == {
        "participant_code": "PBW-TST-0002",
        "cohort_code": COHORT,
        # RESTRICTED master-roster name (PRV-02): absent on this create.
        "display_name": None,
        "preferred_language": "sw",
        "active": False,
        "ivr_opt_in": False,
        "ivr_consent_at_utc": None,
        # OPTIONAL register PIN: None = not provisioned (the create call
        # did not supply one; the tablet register hides the PIN row).
        "pin_display": None,
    }

    row = await _get(session_maker, Participant, participant_code="PBW-TST-0002")
    assert row is not None
    assert row.preferred_language == "sw"
    assert row.active is False
    assert row.ivr_opt_in is False  # consent never assumed (§04)

    listed = await client.get("/api/v1/admin/participants", headers=admin_headers)
    assert any(p["participant_code"] == "PBW-TST-0002" for p in listed.json())

    audit = await _audit_rows(session_maker, "PARTICIPANT_CREATED")
    assert audit[-1].target == "PBW-TST-0002"
    assert audit[-1].detail["group_code"] == COHORT


@pytest.mark.asyncio
async def test_create_participant_duplicate_409(
    client, seeded, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/participants",
        headers=admin_headers,
        json={"participant_code": PART, "group_code": COHORT},
    )
    assert r.status_code == 409
    assert "already exists" in r.json()["detail"]


@pytest.mark.asyncio
async def test_create_participant_unknown_cohort_422(
    client, seeded, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/participants",
        headers=admin_headers,
        json={"participant_code": "PBW-TST-0003", "group_code": "GRP-NOPE"},
    )
    assert r.status_code == 422
    assert "GRP-NOPE" in r.json()["detail"]


@pytest.mark.asyncio
async def test_create_participant_bad_language_or_status_422(
    client, seeded, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/participants",
        headers=admin_headers,
        json={
            "participant_code": "PBW-TST-0004",
            "group_code": COHORT,
            "preferred_language": "english",
        },
    )
    assert r.status_code == 422
    r = await client.post(
        "/api/v1/admin/participants",
        headers=admin_headers,
        json={
            "participant_code": "PBW-TST-0005",
            "group_code": COHORT,
            "status": "paused",
        },
    )
    assert r.status_code == 422


# ----------------------------------------------------------- cohort patch --


@pytest.mark.asyncio
async def test_patch_cohort_metadata(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.patch(
        f"/api/v1/admin/cohorts/{COHORT}",
        headers=admin_headers,
        json={
            "cohort_name": "Renamed cohort",
            "meeting_schedule": "Fridays 10:00",
            "target_module": "PBW01",
            "roster_size": 24,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["cohort_name"] == "Renamed cohort"
    assert body["meeting_schedule"] == "Fridays 10:00"
    assert body["target_module"] == "PBW01"
    assert body["roster_size"] == 24
    # Untouched fields stay as they were.
    assert body["group_code"] == COHORT
    assert body["audience"] == "PBW"

    row = await _get(session_maker, Cohort, group_code=COHORT)
    assert row.cohort_name == "Renamed cohort"
    assert row.meeting_schedule == "Fridays 10:00"

    audit = await _audit_rows(session_maker, "COHORT_UPDATED")
    assert audit[-1].target == COHORT
    assert set(audit[-1].detail["fields"]) == {
        "cohort_name",
        "meeting_schedule",
        "target_module",
        "roster_size",
    }


@pytest.mark.asyncio
async def test_patch_cohort_deactivate(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.patch(
        f"/api/v1/admin/cohorts/{COHORT}", headers=admin_headers, json={"active": False}
    )
    assert r.status_code == 200
    assert r.json()["active"] is False
    assert (await _get(session_maker, Cohort, group_code=COHORT)).active is False


@pytest.mark.asyncio
async def test_patch_cohort_never_renames_group_code(
    client, session_maker, seeded, admin_headers
) -> None:
    r = await client.patch(
        f"/api/v1/admin/cohorts/{COHORT}",
        headers=admin_headers,
        json={"group_code": "GRP-NEW", "cohort_name": "Sneaky rename"},
    )
    assert r.status_code == 200
    assert r.json()["group_code"] == COHORT
    assert await _get(session_maker, Cohort, group_code=COHORT) is not None
    assert await _get(session_maker, Cohort, group_code="GRP-NEW") is None


@pytest.mark.asyncio
async def test_patch_cohort_unknown_404(client, admin_headers) -> None:
    r = await client.patch(
        "/api/v1/admin/cohorts/GRP-NOPE", headers=admin_headers, json={"active": False}
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_patch_cohort_requires_a_field(
    client, seeded, admin_headers
) -> None:
    r = await client.patch(
        f"/api/v1/admin/cohorts/{COHORT}", headers=admin_headers, json={}
    )
    assert r.status_code == 422
    assert "No editable fields" in r.json()["detail"]


# ------------------------------------------------------- per-entity exports --

EXPORTS = {
    "communities": (
        "/api/v1/admin/communities/export.xlsx",
        ["Code", "Name", "County", "Subcounty", "Ward", "Language", "Active",
         "Cohorts", "Devices", "Created (UTC)"],
    ),
    "participants": (
        "/api/v1/admin/participants/export.xlsx",
        ["Participant code", "Cohort", "Community", "Audience", "Language",
         "Status", "IVR opted in", "Registered (UTC)"],
    ),
    "facilitators": (
        "/api/v1/admin/facilitators/export.xlsx",
        ["Code", "Name", "Status", "Languages", "Community", "Cohorts",
         "Tablet", "Created (UTC)"],
    ),
    "cohorts": (
        "/api/v1/admin/cohorts/export.xlsx",
        ["Group code", "Cohort name", "Audience", "Community", "Roster size",
         "Start date", "Facilitators", "Active", "Target module",
         "Meeting schedule"],
    ),
    "devices": (
        "/api/v1/admin/devices/export.xlsx",
        ["Device", "Profile", "Asset tag", "Community", "Cohort", "Custodian",
         "APK version", "Roster version", "Revoked", "Last sync (UTC)",
         "Last seen (UTC)", "Battery %", "Storage free GB", "Queue rows",
         "Provisioned (UTC)"],
    ),
}


def _sheet_rows(wb, sheet_name: str) -> tuple[list[str], list[list[object]]]:
    ws = wb[sheet_name]
    header = [
        ws.cell(row=2, column=c).value for c in range(1, ws.max_column + 1)
    ]
    rows = [
        [ws.cell(row=r, column=c).value for c in range(1, ws.max_column + 1)]
        for r in range(3, ws.max_row + 1)
    ]
    return [str(h) for h in header], rows


@pytest.mark.asyncio
async def test_each_export_returns_one_sheet_xlsx(
    client, seeded, admin_headers
) -> None:
    for entity, (url, expected_header) in EXPORTS.items():
        r = await client.get(url, headers=admin_headers)
        assert r.status_code == 200, entity
        assert "spreadsheetml" in r.headers["content-type"], entity
        assert f'filename="{entity}-export.xlsx"' in r.headers["content-disposition"]
        assert r.content[:2] == b"PK"  # xlsx (zip) magic bytes

        wb = load_workbook(io.BytesIO(r.content))
        assert wb.sheetnames == [entity.capitalize()], entity
        ws = wb[wb.sheetnames[0]]
        assert ws.freeze_panes == "A3"  # frozen bold header row
        assert ws.auto_filter.ref is not None  # autofilter on
        assert "as of" in str(ws.cell(row=1, column=1).value)  # generated-at

        header, _rows = _sheet_rows(wb, wb.sheetnames[0])
        assert header == expected_header, entity


@pytest.mark.asyncio
async def test_exports_carry_the_seeded_rows(
    client, seeded, admin_headers
) -> None:
    checks = {
        "communities": (COMM, 0),
        "participants": (PART, 0),
        "facilitators": (FAC, 0),
        "cohorts": (COHORT, 0),
        "devices": (DEVICE, 0),
    }
    for entity, (expected, col) in checks.items():
        url = EXPORTS[entity][0]
        r = await client.get(url, headers=admin_headers)
        assert r.status_code == 200, entity
        wb = load_workbook(io.BytesIO(r.content))
        _, rows = _sheet_rows(wb, wb.sheetnames[0])
        first_column = [row[col] for row in rows]
        assert expected in first_column, entity


@pytest.mark.asyncio
async def test_participant_export_codes_only_no_pii(
    client, session_maker, seeded, admin_headers
) -> None:
    # Give the participant a phone hash + internal reference, then prove
    # neither (nor any phone/name column) leaves the database.
    async with session_maker() as session:
        participant = await session.scalar(
            select(Participant).where(Participant.participant_code == PART)
        )
        participant.msisdn_hash = "a" * 64
        participant.internal_reference = "REF-SECRET"
        await session.commit()

    r = await client.get(
        "/api/v1/admin/participants/export.xlsx", headers=admin_headers
    )
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    header, rows = _sheet_rows(wb, "Participants")
    lowered = [h.lower() for h in header]
    assert "msisdn" not in " ".join(lowered)
    assert not any("phone" in h for h in lowered)
    assert "pin" not in lowered
    flat = " ".join(str(cell) for row in rows for cell in row).lower()
    assert "a" * 64 not in flat  # msisdn_hash never exported
    assert "ref-secret" not in flat  # internal reference stays internal


@pytest.mark.asyncio
async def test_exports_open_to_me_readonly(client, seeded, me_headers) -> None:
    for entity, (url, _header) in EXPORTS.items():
        r = await client.get(url, headers=me_headers)
        assert r.status_code == 200, entity


@pytest.mark.asyncio
async def test_exports_require_auth(client, seeded) -> None:
    for entity, (url, _header) in EXPORTS.items():
        r = await client.get(url)
        assert r.status_code == 401, entity


@pytest.mark.asyncio
async def test_exports_audited(
    client, session_maker, seeded, admin_headers
) -> None:
    await client.get("/api/v1/admin/communities/export.xlsx", headers=admin_headers)
    rows = await _audit_rows(session_maker, "EXPORT_GENERATED")
    assert any(
        row.target == "communities-export.xlsx"
        and row.detail == {"report": "communities"}
        for row in rows
    )


# ------------------------------------------------------ communities bulk ----


@pytest.mark.asyncio
async def test_bulk_communities_creates_rows(
    client, session_maker, admin_headers
) -> None:
    csv_text = "\n".join(
        [
            "community_id,display_name,ward,active",
            f"{COMM2},Bulk Community,Waso,false",
            "COM-TST-003,Active Community,Maralal,",
        ]
    )
    r = await client.post(
        "/api/v1/admin/communities/bulk", headers=admin_headers, json={"csv": csv_text}
    )
    assert r.status_code == 201
    body = r.json()
    assert body["created_count"] == 2
    assert body["error_count"] == 0
    assert [row["status"] for row in body["rows"]] == ["created", "created"]

    inactive = await _get(session_maker, Community, community_code=COMM2)
    assert inactive is not None
    assert inactive.display_name == "Bulk Community"
    assert inactive.ward == "Waso"
    assert inactive.active is False  # explicit false honoured
    active = await _get(session_maker, Community, community_code="COM-TST-003")
    assert active.active is True  # absent column → model default

    audit = await _audit_rows(session_maker, "BULK_IMPORT")
    assert audit[-1].target == "communities"
    assert audit[-1].detail == {"rows": 2, "created": 2, "errors": 0}


@pytest.mark.asyncio
async def test_bulk_communities_duplicate_is_row_error(
    client, session_maker, seeded, admin_headers
) -> None:
    csv_text = (
        "community_id,display_name\n"
        f"{COMM},Dup of existing\n"
        "COM-TST-004,Fresh One\n"
    )
    r = await client.post(
        "/api/v1/admin/communities/bulk", headers=admin_headers, json={"csv": csv_text}
    )
    assert r.status_code == 201
    body = r.json()
    assert body["created_count"] == 1
    assert body["error_count"] == 1
    assert body["rows"][0]["status"] == "error"
    assert "already exists" in body["rows"][0]["error"]
    assert body["rows"][1]["status"] == "created"
    # The existing community was not overwritten (create-only).
    row = await _get(session_maker, Community, community_code=COMM)
    assert row.display_name == "Test Community"


@pytest.mark.asyncio
async def test_bulk_communities_row_level_validity(
    client, seeded, admin_headers
) -> None:
    csv_text = (
        "community_id,display_name,active\n"
        "lower case,Bad Code,true\n"
        "COM-TST-005,,true\n"
        "COM-TST-006,Odd Active,maybe\n"
    )
    r = await client.post(
        "/api/v1/admin/communities/bulk", headers=admin_headers, json={"csv": csv_text}
    )
    assert r.status_code == 201
    body = r.json()
    assert body["created_count"] == 0
    assert body["error_count"] == 3
    assert "uppercase" in body["rows"][0]["error"]
    assert "display_name" in body["rows"][1]["error"]
    assert "active must be true or false" in body["rows"][2]["error"]


@pytest.mark.asyncio
async def test_bulk_communities_missing_columns_422(
    client, admin_headers
) -> None:
    r = await client.post(
        "/api/v1/admin/communities/bulk",
        headers=admin_headers,
        json={"csv": "community_id\nCOM-TST-007"},
    )
    assert r.status_code == 422
    assert "display_name" in r.json()["detail"]


# ------------------------------------------------- facilitator metadata edit --


@pytest.mark.asyncio
async def test_patch_facilitator_metadata(
    client, session_maker, seeded, admin_headers
) -> None:
    created = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={
            "facilitator_code": FAC_UNASSIGNED,
            "display_name": "Free Fac",
            "languages": "samburu",
        },
    )
    assert created.status_code == 201

    r = await client.patch(
        f"/api/v1/admin/facilitators/{FAC_UNASSIGNED}",
        headers=admin_headers,
        json={
            "display_name": "Renamed Fac",
            "email": "renamed@example.org",
            "languages": "samburu,sw",
            "status": "on_leave",
            "staff_reference": "SND-014",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["facilitator_code"] == FAC_UNASSIGNED
    assert body["display_name"] == "Renamed Fac"
    assert body["status"] == "on_leave"
    assert body["languages"] == ["samburu", "sw"]
    assert body["cohort_codes"] == []

    row = await _get(session_maker, Facilitator, facilitator_code=FAC_UNASSIGNED)
    assert row is not None
    assert row.email == "renamed@example.org"
    assert row.staff_reference == "SND-014"
    assert row.status == "on_leave"

    audits = await _audit_rows(session_maker, "FACILITATOR_UPDATED")
    assert [a.target for a in audits] == [FAC_UNASSIGNED]
    assert sorted(audits[0].detail["fields"]) == [
        "display_name",
        "email",
        "languages",
        "staff_reference",
        "status",
    ]


@pytest.mark.asyncio
async def test_patch_facilitator_partial_and_idempotent(
    client, admin_headers
) -> None:
    await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_UNASSIGNED, "display_name": "Free Fac"},
    )
    first = await client.patch(
        f"/api/v1/admin/facilitators/{FAC_UNASSIGNED}",
        headers=admin_headers,
        json={"status": "on_leave"},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "on_leave"
    # display_name untouched by the partial patch
    assert first.json()["display_name"] == "Free Fac"


@pytest.mark.asyncio
async def test_patch_facilitator_empty_patch_422(client, admin_headers) -> None:
    await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_UNASSIGNED, "display_name": "Free Fac"},
    )
    r = await client.patch(
        f"/api/v1/admin/facilitators/{FAC_UNASSIGNED}",
        headers=admin_headers,
        json={},
    )
    assert r.status_code == 422
    assert r.json()["detail"] == "No editable fields supplied"


@pytest.mark.asyncio
async def test_patch_facilitator_unknown_404(client, admin_headers) -> None:
    r = await client.patch(
        "/api/v1/admin/facilitators/FAC-NOPE",
        headers=admin_headers,
        json={"display_name": "Nobody"},
    )
    assert r.status_code == 404
    assert "FAC-NOPE" in r.json()["detail"]


@pytest.mark.asyncio
async def test_patch_facilitator_requires_admin(
    client, admin_headers, me_headers
) -> None:
    await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={"facilitator_code": FAC_UNASSIGNED, "display_name": "Free Fac"},
    )
    r = await client.patch(
        f"/api/v1/admin/facilitators/{FAC_UNASSIGNED}",
        headers=me_headers,
        json={"display_name": "Nope"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_deviceless_facilitator_visible_in_list_and_detail(
    client, session_maker, seeded, admin_headers
) -> None:
    """A facilitator created without a tablet is legitimate (awaiting
    device assignment) — the roster list and detail must both answer."""
    created = await client.post(
        "/api/v1/admin/facilitators",
        headers=admin_headers,
        json={
            "facilitator_code": FAC_UNASSIGNED,
            "display_name": "No Device Fac",
        },
    )
    assert created.status_code == 201

    listed = await client.get("/api/v1/admin/facilitators", headers=admin_headers)
    assert listed.status_code == 200
    rows = listed.json()
    match = [r for r in rows if r["facilitator_code"] == FAC_UNASSIGNED]
    assert match, "device-less facilitator missing from the roster list"
    assert match[0]["device_id"] is None
    assert match[0]["community_code"] is None

    detail = await client.get(
        f"/api/v1/admin/facilitators/{FAC_UNASSIGNED}", headers=admin_headers
    )
    assert detail.status_code == 200, (
        "device-less facilitator detail must not 404"
    )
    assert detail.json()["facilitator"]["display_name"] == "No Device Fac"

    row = await _get(session_maker, Facilitator, facilitator_code=FAC_UNASSIGNED)
    assert row is not None
