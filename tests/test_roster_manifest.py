"""Roster manifest, the tablet's pull-and-cache contract.

Covers the three truths the register depends on:
  1. facilitators linked to THIS device only (another tablet's facilitator
     never leaks in),
  2. version-gated change detection (same roster -> changed=false with empty
     collections; any edit -> new version),
  3. participant adaptivity: PIN optional per person, inactive participants
     dropped, labels derived from the code (never a name, §04 KDPA).
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, create_admin_token
from app.models import (
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    SupportContact,
    TabletDevice,
)

TEST_DEVICE_ID = "TAB-SMB-C-004"  # conftest seeds this device, not revoked
OTHER_DEVICE_ID = "TAB-ROSTER-OTHER"


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


@pytest_asyncio.fixture
async def seeded_roster(session_maker: async_sessionmaker[AsyncSession]) -> None:
    """Facilitator 01 on THIS device with two MIL groups; Facilitator 02 on
    another tablet (must never appear in this device's manifest)."""
    async with session_maker() as session:
        community = Community(community_code="COM-RST-01", display_name="Maralal central")
        session.add(community)
        await session.flush()

        cohort = Cohort(
            group_code="GRP-SMBC-MIL-01",
            community_id=community.id,
            audience="MIL",
            cohort_name="Mothers-in-law Group 01",
        )
        session.add(cohort)
        await session.flush()

        fac_own = Facilitator(
            facilitator_code="FAC-001",
            display_name="Facilitator 01",
            device_id=TEST_DEVICE_ID,
            login_code="1234",
        )
        fac_other = Facilitator(
            facilitator_code="FAC-002",
            display_name="Facilitator 02",
            device_id=OTHER_DEVICE_ID,
        )
        # The device rows must land BEFORE the facilitators that reference
        # them. CI's real PostgreSQL enforces the FK; SQLite does not.
        session.add(TabletDevice(tablet_device_id=OTHER_DEVICE_ID, device_profile="FACILITATOR"))
        await session.flush()
        session.add_all([fac_own, fac_other])
        await session.flush()

        session.add(
            FacilitatorAssignment(
                facilitator_id=fac_own.id,
                cohort_id=cohort.id,
                valid_from="2027-01-02",
                is_current=True,
            )
        )
        session.add(
            FacilitatorAssignment(
                facilitator_id=fac_other.id,
                cohort_id=cohort.id,
                valid_from="2027-01-02",
                is_current=True,
            )
        )

        session.add_all(
            [
                Participant(
                    participant_code="GRP-SMBC-MIL-01-P01",
                    cohort_id=cohort.id,
                    pin_display="0182",
                ),
                Participant(
                    participant_code="GRP-SMBC-MIL-01-P02",
                    cohort_id=cohort.id,
                    pin_display=None,
                ),
                Participant(
                    participant_code="GRP-SMBC-MIL-01-P03",
                    cohort_id=cohort.id,
                    active=False,
                    pin_display="0999",
                ),
            ]
        )
        await session.commit()


@pytest.mark.asyncio
async def test_unprovisioned_device_gets_empty_manifest(client, device_headers):
    """No facilitator linked -> empty manifest, NOT an error: an unprovisioned
    tablet keeps its preloaded fixtures (no-wipe guard on the client)."""
    resp = await client.get("/api/v1/roster/manifest", headers=device_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["changed"] is True
    assert body["facilitators"] == []
    assert body["groups"] == []
    assert body["participants"] == []
    assert body["features"]["participant_pins"] is False
    assert body["features"]["ivr_linkage"] is True


@pytest.mark.asyncio
async def test_manifest_scopes_to_this_device_only(client, device_headers, seeded_roster):
    resp = await client.get("/api/v1/roster/manifest", headers=device_headers)
    assert resp.status_code == 200
    body = resp.json()

    # Only THIS device's facilitator; the other tablet's facilitator leaks nothing.
    assert [f["reference"] for f in body["facilitators"]] == ["FAC-001"]
    # The typed keypad code is the admin-provisioned login_code, not "FAC-001".
    assert body["facilitators"][0]["code"] == "1234"
    assert [g["group_code"] for g in body["groups"]] == ["GRP-SMBC-MIL-01"]
    assert body["groups"][0]["audience"] == "MIL"

    # Inactive participant dropped; active ones keep derived labels (no names §04).
    codes = [p["participant_code"] for p in body["participants"]]
    assert codes == ["GRP-SMBC-MIL-01-P01", "GRP-SMBC-MIL-01-P02"]
    labels = [p["display_label"] for p in body["participants"]]
    assert labels == ["Participant 01", "Participant 02"]

    # PIN is per-participant truth: provisioned -> present, not -> null.
    pins = {p["participant_code"]: p["pin"] for p in body["participants"]}
    assert pins["GRP-SMBC-MIL-01-P01"] == "0182"
    assert pins["GRP-SMBC-MIL-01-P02"] is None
    assert body["features"]["participant_pins"] is True


@pytest.mark.asyncio
async def test_version_gate_same_roster_answers_unchanged(client, device_headers, seeded_roster):
    first = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()
    assert first["changed"] is True

    same = (
        await client.get(
            "/api/v1/roster/manifest",
            params={"client_version": first["roster_version"]},
            headers=device_headers,
        )
    ).json()
    assert same["roster_version"] == first["roster_version"]
    assert same["changed"] is False
    # Unchanged answer carries empty collections, the client keeps its cache.
    assert same["facilitators"] == []
    assert same["participants"] == []


@pytest.mark.asyncio
async def test_version_moves_when_admin_edits_roster(
    client, device_headers, seeded_roster, session_maker
):
    first = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()

    async with session_maker() as session:
        from sqlalchemy import select

        stmt = select(Participant).where(
            Participant.participant_code == "GRP-SMBC-MIL-01-P02"
        )
        participant = (await session.scalars(stmt)).one()
        participant.pin_display = "0455"
        await session.commit()

    second = (
        await client.get(
            "/api/v1/roster/manifest",
            params={"client_version": first["roster_version"]},
            headers=device_headers,
        )
    ).json()
    assert second["changed"] is True
    assert second["roster_version"] != first["roster_version"]
    pins = {p["participant_code"]: p["pin"] for p in second["participants"]}
    assert pins["GRP-SMBC-MIL-01-P02"] == "0455"


@pytest.mark.asyncio
async def test_revoked_device_is_rejected(client, revoked_headers, seeded_roster):
    resp = await client.get("/api/v1/roster/manifest", headers=revoked_headers)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_manifest_updates_device_fleet_row(
    client, device_headers, seeded_roster, session_maker
):
    """The admin fleet page reads roster_version + last_seen off the device
    row, the manifest pull keeps both honest."""
    await client.get("/api/v1/roster/manifest", headers=device_headers)
    async with session_maker() as session:
        device = await session.get(TabletDevice, TEST_DEVICE_ID)
        assert device is not None
        assert device.roster_version is not None
        assert len(device.roster_version) == 12
        assert device.last_seen_at_utc is not None


# ------------------------------------------- PIN provisioning (§04) --------


@pytest.mark.asyncio
async def test_pin_provision_and_clear_via_admin(
    client, admin_headers, session_maker, device_headers
):
    """PINs are provisioned through the audited per-participant path only
    (bulk import rejects a pin column by design). The manifest carries the
    truth: provisioned -> pin present; cleared -> null."""
    async with session_maker() as session:
        community = Community(community_code="COM-RST-02", display_name="Archer's Post")
        session.add(community)
        await session.flush()
        cohort = Cohort(
            group_code="GRP-RST-02",
            community_id=community.id,
            audience="MIL",
            cohort_name="MIL Group 02",
        )
        session.add(cohort)
        await session.flush()
        fac = Facilitator(
            facilitator_code="FAC-RST-02",
            display_name="Facilitator 02",
            device_id=TEST_DEVICE_ID,
            login_code="5678",
        )
        session.add(fac)
        await session.flush()
        session.add(
            FacilitatorAssignment(
                facilitator_id=fac.id,
                cohort_id=cohort.id,
                valid_from="2027-01-02",
                is_current=True,
            )
        )
        await session.commit()
        cohort_code = cohort.group_code

    created = await client.post(
        "/api/v1/admin/participants",
        json={
            "participant_code": "GRP-RST-02-P01",
            "group_code": cohort_code,
            "pin": "0455",
        },
        headers=admin_headers,
    )
    assert created.status_code == 201

    manifest = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()
    pins = {p["participant_code"]: p["pin"] for p in manifest["participants"]}
    assert pins["GRP-RST-02-P01"] == "0455"

    cleared = await client.patch(
        "/api/v1/admin/participants/GRP-RST-02-P01/pin",
        json={"pin": None},
        headers=admin_headers,
    )
    assert cleared.status_code == 200
    manifest2 = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()
    pins2 = {p["participant_code"]: p["pin"] for p in manifest2["participants"]}
    assert pins2["GRP-RST-02-P01"] is None


@pytest.mark.asyncio
async def test_pin_patch_rejects_non_digits(
    client, admin_headers, session_maker, device_headers
):
    async with session_maker() as session:
        community = Community(community_code="COM-RST-03", display_name="Baragoi")
        session.add(community)
        await session.flush()
        cohort = Cohort(
            group_code="GRP-RST-03",
            community_id=community.id,
            audience="MIL",
            cohort_name="MIL Group 03",
        )
        session.add(cohort)
        await session.commit()

    resp = await client.post(
        "/api/v1/admin/participants",
        json={"participant_code": "GRP-RST-03-P01", "group_code": "GRP-RST-03"},
        headers=admin_headers,
    )
    assert resp.status_code == 201

    bad = await client.patch(
        "/api/v1/admin/participants/GRP-RST-03-P01/pin",
        json={"pin": "12ab"},
        headers=admin_headers,
    )
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_facilitator_login_code_provisioned_via_admin(
    client, admin_headers, session_maker, device_headers
):
    """The admin creates a facilitator WITH a keypad code, then rotates it.
    The manifest always carries the current code, the tablet login key."""
    created = await client.post(
        "/api/v1/admin/facilitators",
        json={
            "facilitator_code": "FAC-RST-10",
            "display_name": "Facilitator 10",
            "device_id": TEST_DEVICE_ID,
            "login_code": "4321",
        },
        headers=admin_headers,
    )
    assert created.status_code == 201

    manifest = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()
    codes = {f["reference"]: f["code"] for f in manifest["facilitators"]}
    assert codes["FAC-RST-10"] == "4321"

    rotated = await client.patch(
        "/api/v1/admin/facilitators/FAC-RST-10",
        json={"login_code": "9999"},
        headers=admin_headers,
    )
    assert rotated.status_code == 200

    manifest2 = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()
    codes2 = {f["reference"]: f["code"] for f in manifest2["facilitators"]}
    assert codes2["FAC-RST-10"] == "9999"


@pytest.mark.asyncio
async def test_facilitator_login_code_rejects_non_digits(client, admin_headers):
    bad = await client.post(
        "/api/v1/admin/facilitators",
        json={
            "facilitator_code": "FAC-RST-11",
            "display_name": "Facilitator 11",
            "login_code": "12ab",
        },
        headers=admin_headers,
    )
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_facilitators_list_exposes_login_code(
    client, admin_headers, device_headers
):
    """The admin portal needs to SEE the code to hand it to the facilitator
    and verify device sign-in during training, the list answers carry it."""
    created = await client.post(
        "/api/v1/admin/facilitators",
        json={
            "facilitator_code": "FAC-RST-20",
            "display_name": "Facilitator 20",
            "device_id": TEST_DEVICE_ID,
            "login_code": "2468",
        },
        headers=admin_headers,
    )
    assert created.status_code == 201
    # The create + patch responses carry the code too.
    assert created.json()["login_code"] == "2468"

    listed = await client.get("/api/v1/admin/facilitators", headers=admin_headers)
    assert listed.status_code == 200
    row = next(f for f in listed.json() if f["facilitator_code"] == "FAC-RST-20")
    assert row["login_code"] == "2468"

    detail = await client.get("/api/v1/admin/facilitators/FAC-RST-20", headers=admin_headers)
    assert detail.status_code == 200
    assert detail.json()["facilitator"]["login_code"] == "2468"


@pytest.mark.asyncio
async def test_archived_group_syncs_with_active_flag(
    client, device_headers, session_maker, seeded_roster
) -> None:
    """An archived group stays on the wire with active=false: the device
    keeps its history linkage while pickers hide it (A05)."""
    async with session_maker() as s:
        cohort = await s.scalar(select(Cohort).where(Cohort.group_code == "GRP-SMBC-MIL-01"))
        assert cohort is not None
        cohort.active = False
        await s.commit()

    r = await client.get("/api/v1/roster/manifest", headers=device_headers)
    assert r.status_code == 200
    mine = [g for g in r.json()["groups"] if g["group_code"] == "GRP-SMBC-MIL-01"]
    assert mine and mine[0]["active"] is False


@pytest.mark.asyncio
async def test_help_numbers_reach_the_tablet_they_are_for(
    client, device_headers, seeded_roster, session_maker
) -> None:
    """Programme-wide numbers and this tablet's community only, in display
    order, without paused or out-of-date ones; a changed number is a new
    version, so the tablet fetches it."""

    def contact(contact_id: str, priority: int, **fields) -> SupportContact:
        return SupportContact(
            contact_id=contact_id,
            role=contact_id,
            phone="+254 700 000 000",
            display_priority=priority,
            **{"scope_type": "global", **fields},
        )

    async with session_maker() as session:
        session.add(Community(community_code="COM-RST-02", display_name="Elsewhere"))
        await session.flush()
        session.add_all(
            [
                contact("OFFICE", 2),
                contact("CLINIC", 1, scope_type="community", community_code="COM-RST-01"),
                contact("OTHER", 1, scope_type="community", community_code="COM-RST-02"),
                contact("PAUSED", 1, status="inactive"),
                contact("ENDED", 1, active_to="2020-01-01"),
                contact("LATER", 1, active_from="2999-01-01"),
            ]
        )
        await session.commit()

    first = (await client.get("/api/v1/roster/manifest", headers=device_headers)).json()
    assert [c["role"] for c in first["support_contacts"]] == ["CLINIC", "OFFICE"]

    async with session_maker() as session:
        row = await session.get(SupportContact, "OFFICE")
        row.phone = "+254 711 111 111"
        await session.commit()
    second = (
        await client.get(
            f"/api/v1/roster/manifest?client_version={first['roster_version']}",
            headers=device_headers,
        )
    ).json()
    assert second["changed"] is True
    assert second["support_contacts"][1]["phone"] == "+254 711 111 111"
