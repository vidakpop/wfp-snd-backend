"""Admin staff authentication (login / me / MFA-TOTP). Owned by the
backend-auth ticket — fill in this module only."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/auth", tags=["admin-auth"])
