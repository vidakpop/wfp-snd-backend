"""Sync ingest (idempotent batch + USB fallback stub)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.core.security import Principal, require_device
from app.schemas.sync import SyncAckResponse, SyncBatch
from app.services.ingest_service import IngestService, verify_payload_sha256

router = APIRouter(prefix="/sync", tags=["sync"])

CONTRACT_VERSION = "1.0.1"


@router.post(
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
    # An enrolled tablet may only report as itself. Minted tokens predate this
    # check and keep the old behaviour.
    if principal.install_id and batch.header.tablet_device_id != principal.subject:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="batch belongs to another tablet",
        )
    # Payload integrity (X-Payload-SHA256 vs raw body when provided)
    raw = await request.body()
    if not verify_payload_sha256(raw, request.headers.get("x-payload-sha256")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="payload sha256 mismatch"
        )

    service = IngestService(request.state.db)
    return await service.ingest(batch, payload_sha256=request.headers.get("x-payload-sha256"))


@router.post("/usb-upload", status_code=501)
async def usb_upload() -> dict:
    """Phase 3: decrypt OLRA_<tablet>_<date>.json.gz.enc (AES-256-GCM) and run the
    identical idempotent pipeline as /sync/batch."""
    return {"detail": "usb-upload lands in the Phase 3 hardening sprint"}
