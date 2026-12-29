"""Legacy admin stubs (provision/revoke) — real endpoints land via
app/api/v1/admin_programme.py (read API) and the provisioning sprint."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/devices", status_code=501)
async def provision_device() -> dict:
    """Phase 1B: provision tablet_device_id + device_profile + per-device JWT."""
    return {"detail": "admin device provisioning lands in the Phase 1B sprint"}


@router.post("/devices/{device_id}/revoke", status_code=501)
async def revoke_device(device_id: str) -> dict:
    """Phase 3: lost/stolen tablet revocation (401_REVOKED on next contact)."""
    return {"detail": f"revocation of {device_id} lands in the Phase 3 sprint"}
