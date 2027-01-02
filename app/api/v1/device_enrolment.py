"""Tablet enrolment: one APK for every tablet.

1. On first launch the tablet makes a random secret and asks to join.
2. An admin approves it for a facilitator; the server assigns the id.
3. The tablet's next poll returns that id and a token bound to this install.

Approval is required because an approved tablet receives participants' names
and PINs: holding the APK must never be enough.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin_actions import _device_response
from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    _as_utc,
    create_device_token,
    require_admin_role,
)
from app.models import Cohort, DeviceEnrolment, Facilitator, FacilitatorAssignment, TabletDevice
from app.schemas.admin_programme import DeviceOut
from app.schemas.enrolment import (
    ApproveEnrolmentRequest,
    EnrolmentOut,
    EnrolRequest,
    EnrolResponse,
)
from app.services.audit import DEVICE_ENROLLED, DEVICE_ENROLMENT_REJECTED, record

router = APIRouter(tags=["device-enrolment"])

_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)
_admin_write = require_admin_role(ROLE_ADMIN)

ID_PREFIX = "TAB-SMB-C-"
# No 0/O or 1/I: the code is read off one screen and compared with another.
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
# The endpoint is public, so the waiting list is bounded. A tablet that has
# not asked for two weeks stops counting, and returns when it asks again.
MAX_WAITING = 200
WAITING_TTL = timedelta(days=14)
# The setup screen asks every 5 seconds, an upgraded tablet every minute.
CONNECTED_WITHIN = timedelta(minutes=3)


def _waiting(now: datetime):
    return (
        DeviceEnrolment.status == "pending",
        DeviceEnrolment.last_contact_at_utc > now - WAITING_TTL,
    )


@router.post(
    "/devices/enrol",
    response_model=EnrolResponse,
    summary="Tablet: ask to join, poll for approval, renew the token",
)
async def enrol(
    body: EnrolRequest, session: AsyncSession = Depends(get_session)
) -> EnrolResponse:
    now = datetime.now(UTC)
    digest = hashlib.sha256(body.install_secret.encode()).hexdigest()
    row = await session.get(DeviceEnrolment, body.install_id)
    if row is None:
        waiting = await session.scalar(
            select(func.count()).select_from(DeviceEnrolment).where(*_waiting(now))
        )
        if (waiting or 0) >= MAX_WAITING:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many tablets are waiting for approval",
            )
        row = DeviceEnrolment(
            install_id=body.install_id,
            secret_sha256=digest,
            code="".join(secrets.choice(_CODE_ALPHABET) for _ in range(6)),
            status="pending",
            claimed_device_id=body.claimed_device_id,
            requested_at_utc=now,
        )
        session.add(row)
    elif not hmac.compare_digest(row.secret_sha256, digest):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown installation"
        )

    row.hardware_id = body.hardware_id
    row.manufacturer = body.manufacturer
    row.model = body.model
    row.os_version = body.os_version
    row.apk_version = body.apk_version
    row.last_contact_at_utc = now

    device = (
        await session.get(TabletDevice, row.tablet_device_id)
        if row.status == "approved" and row.tablet_device_id
        else None
    )
    if device is not None:
        device.last_seen_at_utc = now
        device.apk_version = body.apk_version or device.apk_version
    await session.commit()

    if device is None:
        return EnrolResponse(
            status="pending" if row.status == "pending" else "rejected", code=row.code
        )
    if device.revoked:
        return EnrolResponse(
            status="revoked", code=row.code, tablet_device_id=device.tablet_device_id
        )
    return EnrolResponse(
        status="approved",
        code=row.code,
        tablet_device_id=device.tablet_device_id,
        device_token=create_device_token(
            device.tablet_device_id, install_id=row.install_id
        ),
    )


async def _known_device_id(session: AsyncSession, row: DeviceEnrolment) -> str | None:
    """The id it says it is using now, else the last one this hardware had."""
    if row.claimed_device_id and await session.get(TabletDevice, row.claimed_device_id):
        return row.claimed_device_id
    if row.hardware_id:
        previous = await session.scalar(
            select(DeviceEnrolment.tablet_device_id)
            .where(
                DeviceEnrolment.hardware_id == row.hardware_id,
                DeviceEnrolment.tablet_device_id.is_not(None),
            )
            .order_by(DeviceEnrolment.decided_at_utc.desc())
            .limit(1)
        )
        if previous:
            return previous
    return None


@router.get(
    "/admin/device-enrolments",
    response_model=list[EnrolmentOut],
    summary="Tablets waiting for approval, oldest first",
)
async def list_enrolments(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[EnrolmentOut]:
    now = datetime.now(UTC)
    rows = (
        await session.scalars(
            select(DeviceEnrolment)
            .where(*_waiting(now))
            .order_by(DeviceEnrolment.requested_at_utc)
        )
    ).all()
    return [
        EnrolmentOut(
            install_id=r.install_id,
            code=r.code,
            hardware_id=r.hardware_id,
            manufacturer=r.manufacturer,
            model=r.model,
            os_version=r.os_version,
            apk_version=r.apk_version,
            requested_at_utc=r.requested_at_utc,
            last_contact_at_utc=r.last_contact_at_utc,
            connected=_as_utc(r.last_contact_at_utc) > now - CONNECTED_WITHIN,
            known_device_id=await _known_device_id(session, r),
        )
        for r in rows
    ]


async def _pending_or_error(session: AsyncSession, install_id: str) -> DeviceEnrolment:
    # Locked, so two admins cannot decide the same request at once.
    row = await session.get(DeviceEnrolment, install_id, with_for_update=True)
    if row is None:
        raise HTTPException(status_code=404, detail="This request no longer exists")
    if row.status != "pending":
        raise HTTPException(
            status_code=409, detail=f"This tablet was already {row.status}"
        )
    return row


async def _next_device_id(session: AsyncSession) -> str:
    ids = await session.scalars(
        select(TabletDevice.tablet_device_id).where(
            TabletDevice.tablet_device_id.like(f"{ID_PREFIX}%")
        )
    )
    numbers = [
        int(m.group(1)) for i in ids if (m := re.fullmatch(rf"{ID_PREFIX}(\d+)", i))
    ]
    return f"{ID_PREFIX}{max(numbers, default=0) + 1:03d}"


@router.post(
    "/admin/device-enrolments/{install_id}/approve",
    response_model=DeviceOut,
    summary="Approve a tablet for a facilitator; assigns the next free id",
)
async def approve_enrolment(
    install_id: str,
    body: ApproveEnrolmentRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeviceOut:
    row = await _pending_or_error(session, install_id)
    facilitator = await session.scalar(
        select(Facilitator).where(Facilitator.facilitator_code == body.facilitator_code)
    )
    if facilitator is None:
        raise HTTPException(
            status_code=404, detail=f"facilitator {body.facilitator_code!r} not found"
        )

    if body.tablet_device_id is not None:
        device = await session.get(TabletDevice, body.tablet_device_id)
        if device is None:
            raise HTTPException(
                status_code=404, detail=f"device {body.tablet_device_id!r} not found"
            )
        if device.revoked:
            raise HTTPException(
                status_code=409,
                detail=f"{device.tablet_device_id} is revoked. Restore it first.",
            )
        # One id, one tablet: the installation that held it stops working.
        await session.execute(
            update(DeviceEnrolment)
            .where(
                DeviceEnrolment.tablet_device_id == device.tablet_device_id,
                DeviceEnrolment.status == "approved",
            )
            .values(status="replaced")
        )
    else:
        device = TabletDevice(
            tablet_device_id=await _next_device_id(session), device_profile="FACILITATOR"
        )
        session.add(device)

    cohort = await session.scalar(
        select(Cohort)
        .join(FacilitatorAssignment, FacilitatorAssignment.cohort_id == Cohort.id)
        .where(
            FacilitatorAssignment.facilitator_id == facilitator.id,
            FacilitatorAssignment.is_current.is_(True),
        )
        .order_by(Cohort.group_code)
        .limit(1)
    )
    if cohort is not None:
        device.community_id = cohort.community_id
        device.group_cohort_id = cohort.group_code
    device.custodian_code = facilitator.facilitator_code
    device.apk_version = row.apk_version
    if body.asset_tag and body.asset_tag.strip():
        device.asset_tag = body.asset_tag.strip()

    now = datetime.now(UTC)
    previous_device = facilitator.device_id
    try:
        await session.flush()  # the device row must exist before it is linked
        facilitator.device_id = device.tablet_device_id
        row.status = "approved"
        row.tablet_device_id = device.tablet_device_id
        row.decided_at_utc = now
        row.decided_by = principal.subject
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=DEVICE_ENROLLED,
            target=device.tablet_device_id,
            detail={
                "facilitator_code": facilitator.facilitator_code,
                "previous_device_id": previous_device,
                "model": row.model,
                "reused_id": body.tablet_device_id is not None,
            },
        )
        await session.commit()
    except IntegrityError as exc:
        # Another approval took the same number a moment ago.
        await session.rollback()
        raise HTTPException(
            status_code=409, detail="Another tablet was approved just now. Try again."
        ) from exc
    await session.refresh(device)
    return await _device_response(session, device)


@router.post(
    "/admin/device-enrolments/{install_id}/reject",
    summary="Turn a tablet away",
)
async def reject_enrolment(
    install_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> dict[str, str]:
    row = await _pending_or_error(session, install_id)
    row.status = "rejected"
    row.decided_at_utc = datetime.now(UTC)
    row.decided_by = principal.subject
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=DEVICE_ENROLMENT_REJECTED,
        target=row.code,
        detail={"model": row.model},
    )
    await session.commit()
    return {"install_id": install_id, "status": "rejected"}
