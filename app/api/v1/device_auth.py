"""Tablet device authentication (device-check)."""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request

from app.core.security import Principal, require_device
from app.models import TabletDevice
from app.schemas.sync import DeviceCheckResponse

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/device-check", response_model=DeviceCheckResponse)
async def device_check(
    request: Request,
    principal: Principal = Depends(require_device),
) -> DeviceCheckResponse:
    """Verify a tablet's token + revocation state. 401_REVOKED locks a lost/stolen
    tablet on its next contact with the server."""
    db = request.state.db
    device = await db.get(TabletDevice, principal.subject)
    assert device is not None  # require_device already verified existence
    device.last_seen_at_utc = datetime.now(UTC)
    await db.commit()
    return DeviceCheckResponse(
        tablet_device_id=device.tablet_device_id,
        device_profile=device.device_profile,
        revoked=device.revoked,
        active_package_version=device.active_package_version,
        message="Revoked device - lock the app" if device.revoked else "Device active",
    )
