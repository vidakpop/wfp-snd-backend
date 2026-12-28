"""API v1 routers: health, auth (device-check), sync, packages, reports, admin, ivr.

Phase 1B/3 stubs are explicit and honest - unimplemented endpoints raise 501 with
the milestone they belong to until their sprint lands.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import ORJSONResponse

from app.core.config import get_settings
from app.core.security import Principal, require_device
from app.models import TabletDevice
from app.schemas.sync import DeviceCheckResponse, SyncAckResponse, SyncBatch
from app.services.ingest_service import IngestService, verify_payload_sha256

router = APIRouter()

health_router = APIRouter(tags=["health"])
auth_router = APIRouter(prefix="/auth", tags=["auth"])
sync_router = APIRouter(prefix="/sync", tags=["sync"])
packages_router = APIRouter(prefix="/packages", tags=["packages"])
reports_router = APIRouter(prefix="/reports", tags=["reports"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])
ivr_router = APIRouter(prefix="/ivr", tags=["ivr"])

CONTRACT_VERSION = "1.0.1"


# ------------------------------------------------------------------ health --
@health_router.get("/health", response_class=ORJSONResponse)
async def health() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "app_env": settings.app_env,
        "contract_version": CONTRACT_VERSION,
    }


# -------------------------------------------------------------------- auth --
@auth_router.post("/device-check", response_model=DeviceCheckResponse)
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


# -------------------------------------------------------------------- sync --
@sync_router.post(
    "/batch",
    response_model=SyncAckResponse,
    status_code=200,
    summary="Idempotent gzipped batch ingest + clock-skew reconciliation + signed ACK",
)
async def sync_batch(
    batch: SyncBatch,
    request: Request,
    principal: Principal = Depends(require_device),
) -> SyncAckResponse:
    # Contract gate: reject non-matching contract versions loudly. Additive-only
    # evolution means 1.x clients stay compatible; breaking changes need /api/v2.
    if batch.header.contract_version.rsplit(".", 1)[0] != CONTRACT_VERSION.rsplit(".", 1)[0]:
        raise HTTPException(
            status_code=status.HTTP_426_UPGRADE_REQUIRED,
            detail=(
                f"Contract {batch.header.contract_version} not supported; "
                f"server at {CONTRACT_VERSION}"
            ),
        )
    # Payload integrity (X-Payload-SHA256 vs raw body when provided)
    raw = await request.body()
    if not verify_payload_sha256(raw, request.headers.get("x-payload-sha256")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="payload sha256 mismatch"
        )

    service = IngestService(request.state.db)
    return await service.ingest(batch, payload_sha256=request.headers.get("x-payload-sha256"))


@sync_router.post("/usb-upload", status_code=501)
async def usb_upload() -> dict:
    """Phase 3: decrypt OLRA_<tablet>_<date>.json.gz.enc (AES-256-GCM) and run the
    identical idempotent pipeline as /sync/batch."""
    return {"detail": "usb-upload lands in the Phase 3 hardening sprint"}


# ---------------------------------------------------------------- packages --
@packages_router.get("/latest", status_code=501)
async def packages_latest(profile: str = "FACILITATOR", current: str | None = None) -> dict:
    """Phase 1B: signed manifest metadata + bundle URL for atomic hot-swap (A09)."""
    return {"detail": "package registry lands in the Phase 1B sprint"}


# ----------------------------------------------------------------- reports --
@reports_router.get("/wfp-simplified.xlsx", status_code=501)
async def report_wfp_simplified() -> dict:
    """Phase 1B: Simplified 2-Tab WFP Participant Metrics workbook (Diana &
    Dipanshi's 10 exact metrics)."""
    return {"detail": "Excel exports land in the Phase 1B sprint"}


@reports_router.get("/me-comprehensive.xlsx", status_code=501)
async def report_me_comprehensive() -> dict:
    """Phase 1B: Full multi-tab M&E workbook with filters."""
    return {"detail": "Excel exports land in the Phase 1B sprint"}


# ------------------------------------------------------------------- admin --
@admin_router.post("/devices", status_code=501)
async def provision_device() -> dict:
    """Phase 1B: provision tablet_device_id + device_profile + per-device JWT."""
    return {"detail": "admin device provisioning lands in the Phase 1B sprint"}


@admin_router.post("/devices/{device_id}/revoke", status_code=501)
async def revoke_device(device_id: str) -> dict:
    """Phase 3: lost/stolen tablet revocation (401_REVOKED on next contact)."""
    return {"detail": f"revocation of {device_id} lands in the Phase 3 sprint"}


# --------------------------------------------------------------------- ivr --
@ivr_router.post("/import-usage", status_code=501)
async def ivr_import_usage() -> dict:
    """Phase 3: Safaricom/CPaaS CSV/webhook ingest joined via rct_participant_id
    / salted msisdn_hash."""
    return {"detail": "IVR reconciliation lands in the Phase 3 sprint"}


for _r in (
    health_router,
    auth_router,
    sync_router,
    packages_router,
    reports_router,
    admin_router,
    ivr_router,
):
    router.include_router(_r)
