"""Legacy admin stub — device provisioning lands in its own sprint.
Revocation moved to app/api/v1/admin_actions.py (implemented)."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/devices", status_code=501)
async def provision_device() -> dict:
    """Phase 1B: provision tablet_device_id + device_profile + per-device JWT."""
    return {"detail": "admin device provisioning lands in the Phase 1B sprint"}

