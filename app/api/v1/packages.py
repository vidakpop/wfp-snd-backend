"""Content package registry (Phase 1B stub)."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/packages", tags=["packages"])


@router.get("/latest", status_code=501)
async def packages_latest(profile: str = "FACILITATOR", current: str | None = None) -> dict:
    """Phase 1B: signed manifest metadata + bundle URL for atomic hot-swap (A09)."""
    return {"detail": "package registry lands in the Phase 1B sprint"}
