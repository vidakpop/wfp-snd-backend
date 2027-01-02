"""Tablet enrolment: ask, approve, receive an id, and never share one."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.api.v1 import device_enrolment
from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import (
    AuditLog,
    Cohort,
    Community,
    DeviceEnrolment,
    Facilitator,
    FacilitatorAssignment,
    TabletDevice,
)
from tests.conftest import TEST_DEVICE, make_batch

ENROL = "/api/v1/devices/enrol"
ADMIN = "/api/v1/admin/device-enrolments"


def _auth(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


ADMIN_H = _auth(create_admin_token("admin@test.org", ROLE_ADMIN))
ME_H = _auth(create_admin_token("me@test.org", ROLE_ME_READONLY))


def tablet(**over) -> dict:
    return {
        "install_id": str(uuid.uuid4()),
        "install_secret": uuid.uuid4().hex * 2,
        "hardware_id": uuid.uuid4().hex[:16],
        "manufacturer": "Samsung",
        "model": "SM-X210",
        "os_version": "15",
        "apk_version": "0.1.0",
        **over,
    }


@pytest_asyncio.fixture
async def programme(client, session_maker):
    """Two facilitators with a group; the first already holds TEST_DEVICE."""
    async with session_maker() as s:
        community = Community(community_code="COM-T", display_name="Test")
        s.add(community)
        await s.flush()
        for n in (1, 2):
            fac = Facilitator(
                facilitator_code=f"FAC-T{n}",
                display_name=f"Facilitator {n}",
                login_code=f"100{n}",
                device_id=TEST_DEVICE if n == 1 else None,
            )
            cohort = Cohort(
                group_code=f"GRP-T-MIL-0{n}",
                cohort_name=f"Group {n}",
                audience="MIL",
                community_id=community.id,
            )
            s.add_all([fac, cohort])
            await s.flush()
            s.add(
                FacilitatorAssignment(
                    facilitator_id=fac.id,
                    cohort_id=cohort.id,
                    valid_from=datetime.now(UTC).date().isoformat(),
                    is_current=True,
                )
            )
        await s.commit()
    return client


async def approve(client, body: dict, **payload):
    return await client.post(
        f"{ADMIN}/{body['install_id']}/approve",
        json={"facilitator_code": "FAC-T2", **payload},
        headers=ADMIN_H,
    )


@pytest.mark.asyncio
async def test_two_tablets_get_their_own_ids_and_rosters(programme, session_maker):
    first, second = tablet(), tablet()
    for body in (first, second):
        r = (await programme.post(ENROL, json=body)).json()
        assert r["status"] == "pending"
        assert r["device_token"] is None and r["tablet_device_id"] is None

    listed = (await programme.get(ADMIN, headers=ME_H)).json()
    assert [e["install_id"] for e in listed] == [first["install_id"], second["install_id"]]
    assert "secret" not in str(listed)

    # conftest holds C-004 and C-009, so the next free numbers are 010 and 011.
    r = await approve(programme, first, facilitator_code="FAC-T1", asset_tag=" 356938035643809 ")
    assert r.status_code == 200, r.text
    assert r.json()["tablet_device_id"] == "TAB-SMB-C-010"
    assert r.json()["asset_tag"] == "356938035643809"
    assert r.json()["community_code"] == "COM-T"
    assert r.json()["group_cohort_id"] == "GRP-T-MIL-01"
    assert (await approve(programme, second)).json()["tablet_device_id"] == "TAB-SMB-C-011"
    assert (await programme.get(ADMIN, headers=ADMIN_H)).json() == []

    for body, device_id, fac in (
        (first, "TAB-SMB-C-010", "FAC-T1"),
        (second, "TAB-SMB-C-011", "FAC-T2"),
    ):
        r = (await programme.post(ENROL, json=body)).json()
        assert (r["status"], r["tablet_device_id"]) == ("approved", device_id)
        roster = await programme.get(
            "/api/v1/roster/manifest", headers=_auth(r["device_token"])
        )
        assert [f["reference"] for f in roster.json()["facilitators"]] == [fac]

    async with session_maker() as s:
        actions = (await s.scalars(select(AuditLog.action))).all()
        assert actions.count("DEVICE_ENROLLED") == 2


@pytest.mark.asyncio
async def test_knowing_the_install_id_is_not_enough(programme):
    body = tablet()
    await programme.post(ENROL, json=body)
    await approve(programme, body)
    r = await programme.post(ENROL, json={**body, "install_secret": "0" * 64})
    assert r.status_code == 401
    assert "token" not in r.text.lower()


@pytest.mark.asyncio
async def test_reinstalled_tablet_is_recognised_and_keeps_its_id(programme):
    old = tablet()
    await programme.post(ENROL, json=old)
    device_id = (await approve(programme, old)).json()["tablet_device_id"]
    old_token = (await programme.post(ENROL, json=old)).json()["device_token"]

    new = tablet(hardware_id=old["hardware_id"])
    assert (await programme.post(ENROL, json=new)).json()["status"] == "pending"
    (waiting,) = (await programme.get(ADMIN, headers=ADMIN_H)).json()
    assert waiting["known_device_id"] == device_id

    r = await approve(programme, new, tablet_device_id=device_id)
    assert r.json()["tablet_device_id"] == device_id
    new_token = (await programme.post(ENROL, json=new)).json()["device_token"]
    check = "/api/v1/auth/device-check"
    assert (await programme.post(check, headers=_auth(new_token))).status_code == 200
    # One id, one tablet: the earlier installation stops at once.
    assert (await programme.post(check, headers=_auth(old_token))).status_code == 401
    assert (await programme.post(ENROL, json=old)).json()["status"] == "rejected"


@pytest.mark.asyncio
async def test_older_build_is_offered_the_id_it_carried(programme, device_headers):
    await programme.post(ENROL, json=tablet(claimed_device_id=TEST_DEVICE))
    await programme.post(ENROL, json=tablet(claimed_device_id="TAB-MADE-UP"))
    known = [
        e["known_device_id"] for e in (await programme.get(ADMIN, headers=ADMIN_H)).json()
    ]
    assert known == [TEST_DEVICE, None]

    # The id in use now wins over one the same hardware had earlier.
    earlier = tablet()
    await programme.post(ENROL, json=earlier)
    await approve(programme, earlier)
    upgraded = tablet(hardware_id=earlier["hardware_id"], claimed_device_id=TEST_DEVICE)
    await programme.post(ENROL, json=upgraded)
    rows = (await programme.get(ADMIN, headers=ADMIN_H)).json()
    assert rows[-1]["known_device_id"] == TEST_DEVICE
    # Its minted token keeps working while it waits.
    r = await programme.post("/api/v1/auth/device-check", headers=device_headers)
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_only_admins_decide_and_only_once(programme):
    body = tablet()
    await programme.post(ENROL, json=body)
    url = f"{ADMIN}/{body['install_id']}"
    payload = {"facilitator_code": "FAC-T2"}
    assert (await programme.get(ADMIN)).status_code == 401
    assert (await programme.post(f"{url}/approve", json=payload)).status_code == 401
    r = await programme.post(f"{url}/approve", json=payload, headers=ME_H)
    assert r.status_code == 403
    assert (await programme.post(f"{url}/reject", headers=ME_H)).status_code == 403
    r = await approve(programme, body, facilitator_code="FAC-NOPE")
    assert r.status_code == 404
    r = await approve(programme, body, tablet_device_id="TAB-SMB-C-009")
    assert r.status_code == 409  # revoked in conftest

    assert (await programme.post(f"{url}/reject", headers=ADMIN_H)).status_code == 200
    assert (await programme.post(ENROL, json=body)).json()["status"] == "rejected"
    assert (await approve(programme, body)).status_code == 409


@pytest.mark.asyncio
async def test_revoked_tablet_gets_no_new_token(programme):
    body = tablet()
    await programme.post(ENROL, json=body)
    device_id = (await approve(programme, body)).json()["tablet_device_id"]
    await programme.post(f"/api/v1/admin/devices/{device_id}/revoke", headers=ADMIN_H)
    r = (await programme.post(ENROL, json=body)).json()
    assert (r["status"], r["device_token"]) == ("revoked", None)


@pytest.mark.asyncio
async def test_enrolled_tablet_cannot_sync_as_another(programme):
    body = tablet()
    await programme.post(ENROL, json=body)
    device_id = (await approve(programme, body)).json()["tablet_device_id"]
    headers = _auth((await programme.post(ENROL, json=body)).json()["device_token"])
    batch = make_batch()
    batch["header"]["tablet_device_id"] = TEST_DEVICE
    assert (
        await programme.post("/api/v1/sync/batch", json=batch, headers=headers)
    ).status_code == 403
    batch["header"]["tablet_device_id"] = device_id
    assert (
        await programme.post("/api/v1/sync/batch", json=batch, headers=headers)
    ).status_code == 200


@pytest.mark.asyncio
async def test_waiting_list_is_bounded_and_forgets_silent_tablets(
    programme, session_maker, monkeypatch
):
    monkeypatch.setattr(device_enrolment, "MAX_WAITING", 1)
    first = tablet()
    assert (await programme.post(ENROL, json=first)).status_code == 200
    assert (await programme.post(ENROL, json=tablet())).status_code == 429
    assert (await programme.post(ENROL, json=first)).status_code == 200  # polling still works
    (row,) = (await programme.get(ADMIN, headers=ADMIN_H)).json()
    assert row["connected"] is True

    async with session_maker() as s:
        stored = await s.get(DeviceEnrolment, first["install_id"])
        stored.last_contact_at_utc = datetime.now(UTC) - timedelta(minutes=5)
        await s.commit()
    (row,) = (await programme.get(ADMIN, headers=ADMIN_H)).json()
    assert row["connected"] is False

    async with session_maker() as s:
        row = await s.get(DeviceEnrolment, first["install_id"])
        row.last_contact_at_utc = datetime.now(UTC) - timedelta(days=15)
        await s.commit()
    assert (await programme.post(ENROL, json=tablet())).status_code == 200


@pytest.mark.asyncio
async def test_malformed_requests_are_refused(programme, session_maker):
    for bad in ({"install_id": "x"}, {"install_secret": "short"}, {"model": "m" * 65}):
        assert (await programme.post(ENROL, json=tablet(**bad))).status_code == 422
    async with session_maker() as s:
        assert (await s.scalars(select(DeviceEnrolment))).all() == []
        assert len((await s.scalars(select(TabletDevice))).all()) == 2
