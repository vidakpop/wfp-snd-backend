"""IVR usage import (Phase 3 stub)."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/ivr", tags=["ivr"])


@router.post("/import-usage", status_code=501)
async def ivr_import_usage() -> dict:
    """Phase 3: Safaricom/CPaaS CSV/webhook ingest joined via rct_participant_id
    / salted msisdn_hash."""
    return {"detail": "IVR reconciliation lands in the Phase 3 sprint"}
