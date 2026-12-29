"""Admin programme read API (overview aggregates + entities).
Owned by the backend-data ticket — fill in this module only."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/admin", tags=["admin-programme"])
