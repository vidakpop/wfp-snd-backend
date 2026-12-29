"""Excel report exports (Phase 1B stubs)."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/wfp-simplified.xlsx", status_code=501)
async def report_wfp_simplified() -> dict:
    """Phase 1B: Simplified 2-Tab WFP Participant Metrics workbook (Diana &
    Dipanshi's 10 exact metrics)."""
    return {"detail": "Excel exports land in the Phase 1B sprint"}


@router.get("/me-comprehensive.xlsx", status_code=501)
async def report_me_comprehensive() -> dict:
    """Phase 1B: Full multi-tab M&E workbook with filters."""
    return {"detail": "Excel exports land in the Phase 1B sprint"}
