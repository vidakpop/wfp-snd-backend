"""Health endpoint."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import ORJSONResponse

from app.core.config import get_settings

router = APIRouter(tags=["health"])
CONTRACT_VERSION = "1.0.1"


@router.get("/health", response_class=ORJSONResponse)
async def health() -> dict:
    settings = get_settings()
    return {
        "status": "ok",
        "app_env": settings.app_env,
        "contract_version": CONTRACT_VERSION,
    }
