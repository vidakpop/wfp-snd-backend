"""Admin write actions — alert lifecycle and device revocation.

Contract:
- ME_READONLY keeps full READ access (admin_programme.py) but never
  writes: every mutating route here requires ROLE_ADMIN only.
- Alert actions are idempotent where re-clicking must be safe
  (acknowledged twice, resolved twice) and conflict only where the
  transition is meaningless (acknowledging a resolved alert → 409).
- Every state change appends an alert_events row — the incident
  history the portal renders on the alert detail page.
- Revocation is reversible until the tablet's next server contact
  (401_REVOKED); restore is the undo path for mistaken revokes.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin_programme import _alert_out, _device_out
from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    create_device_token,
    require_admin_role,
)
from app.models import AlertEvent, AlertRecord, Community, TabletDevice
from app.schemas.admin_programme import (
    AcknowledgeAlertRequest,
    AlertEventOut,
    AlertOut,
    DeviceOut,
    ResolveAlertRequest,
)
from app.services.audit import (
    ALERT_ACKNOWLEDGED,
    ALERT_RESOLVED,
    DEVICE_RESTORED,
    DEVICE_REVOKED,
    DEVICE_TOKEN_MINTED,
    record,
)

router = APIRouter(prefix="/admin", tags=["admin-actions"])

# Reads (event history) stay open to both admin roles; writes are ADMIN only.
_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)
_admin_write = require_admin_role(ROLE_ADMIN)


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def _get_alert_or_404(
    alert_code: str, session: AsyncSession
) -> AlertRecord:
    alert = await session.scalar(
        select(AlertRecord).where(AlertRecord.alert_code == alert_code)
    )
    if alert is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"alert {alert_code!r} not found",
        )
    return alert


async def _get_device_or_404(
    device_id: str, session: AsyncSession
) -> TabletDevice:
    device = await session.scalar(
        select(TabletDevice).where(TabletDevice.tablet_device_id == device_id)
    )
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"device {device_id!r} not found",
        )
    return device


def _event_out(e: AlertEvent) -> AlertEventOut:
    return AlertEventOut(
        id=e.id,
        action=e.action,  # type: ignore[arg-type]  # DB values are written here
        actor_email=e.actor_email,
        note=e.note,
        created_at_utc=e.created_at_utc,
    )


async def _append_event(
    session: AsyncSession,
    alert: AlertRecord,
    action: str,
    actor_email: str,
    note: str | None,
) -> None:
    session.add(
        AlertEvent(
            alert_id=alert.id,
            action=action,
            actor_email=actor_email,
            note=note,
        )
    )


# ------------------------------------------------------------------- alerts --


@router.post(
    "/alerts/{alert_code}/acknowledge",
    response_model=AlertOut,
    summary="Acknowledge an open alert (idempotent; 409 if resolved)",
)
async def acknowledge_alert(
    alert_code: str,
    body: AcknowledgeAlertRequest | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> AlertOut:
    alert = await _get_alert_or_404(alert_code, session)
    if alert.status == "resolved":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"alert {alert_code!r} is resolved — acknowledge is not applicable",
        )
    owner = (body.owner.strip() if body and body.owner else None) or None
    if alert.status != "acknowledged":
        alert.status = "acknowledged"
        if owner:
            alert.owner = owner
        await _append_event(session, alert, "acknowledged", principal.subject, None)
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=ALERT_ACKNOWLEDGED,
            target=alert.alert_code,
        )
        try:
            await session.commit()
        except IntegrityError:  # pragma: no cover — defensive
            await session.rollback()
            raise
    else:
        # Idempotent no-op: an owner update alone is allowed without an event.
        if owner and owner != alert.owner:
            alert.owner = owner
            await session.commit()
    await session.refresh(alert)
    return _alert_out(alert)


@router.post(
    "/alerts/{alert_code}/resolve",
    response_model=AlertOut,
    summary="Resolve an alert (from open or acknowledged; idempotent)",
)
async def resolve_alert(
    alert_code: str,
    body: ResolveAlertRequest | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> AlertOut:
    alert = await _get_alert_or_404(alert_code, session)
    note = (body.resolution_note.strip() if body and body.resolution_note else None) or None
    changed_state = alert.status != "resolved"
    changed_note = bool(note) and note != alert.resolution_note
    if changed_state:
        alert.status = "resolved"
        if note:
            alert.resolution_note = note
        await _append_event(session, alert, "resolved", principal.subject, note)
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=ALERT_RESOLVED,
            target=alert.alert_code,
        )
        await session.commit()
    elif changed_note:
        # Idempotent re-resolve updating the note — no extra lifecycle event.
        alert.resolution_note = note
        await session.commit()
    await session.refresh(alert)
    return _alert_out(alert)


@router.get(
    "/alerts/{alert_code}/events",
    response_model=list[AlertEventOut],
    summary="Incident history for one alert (who acted, when, with what note)",
)
async def list_alert_events(
    alert_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[AlertEventOut]:
    alert = await _get_alert_or_404(alert_code, session)
    events = (
        await session.scalars(
            select(AlertEvent)
            .where(AlertEvent.alert_id == alert.id)
            .order_by(AlertEvent.created_at_utc)
        )
    ).all()
    return [_event_out(e) for e in events]


# ------------------------------------------------------------------ devices --


async def _device_response(
    session: AsyncSession, device: TabletDevice
) -> DeviceOut:
    community = None
    if device.community_id:
        community = await session.get(Community, device.community_id)
    return _device_out(
        device,
        now=_utcnow(),
        community_code=community.community_code if community else None,
        community_name=community.display_name if community else None,
    )


@router.post(
    "/devices/{device_id}/token",
    summary="Mint this tablet's device JWT (ADMIN only, audited)",
)
async def mint_device_token(
    device_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> dict[str, str]:
    """Provisioning step: the per-device JWT the tablet presents to every
    /api/v1 call (sync, device-check, packages). Minted once per tablet,
    shown once, audited — the admin pastes it into the tablet's provisioning
    profile during setup. Re-minting is a rotation: the previous token
    keeps working until its exp (tokens are stateless); revoke the device
    to cut off access immediately."""
    device = await _get_device_or_404(device_id, session)
    token = create_device_token(device.tablet_device_id)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=DEVICE_TOKEN_MINTED,
        target=device.tablet_device_id,
    )
    await session.commit()
    return {
        "tablet_device_id": device.tablet_device_id,
        "device_profile": device.device_profile,
        "device_token": token,
    }


@router.post(
    "/devices/{device_id}/revoke",
    response_model=DeviceOut,
    summary="Revoke a lost/stolen tablet (locks the app at next contact)",
)
async def revoke_device(
    device_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeviceOut:
    device = await _get_device_or_404(device_id, session)
    if not device.revoked:
        device.revoked = True
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=DEVICE_REVOKED,
            target=device.tablet_device_id,
        )
        await session.commit()
        await session.refresh(device)
    return await _device_response(session, device)


@router.post(
    "/devices/{device_id}/restore",
    response_model=DeviceOut,
    summary="Undo a mistaken revocation before the tablet's next contact",
)
async def restore_device(
    device_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeviceOut:
    device = await _get_device_or_404(device_id, session)
    if device.revoked:
        device.revoked = False
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=DEVICE_RESTORED,
            target=device.tablet_device_id,
        )
        await session.commit()
        await session.refresh(device)
    return await _device_response(session, device)
