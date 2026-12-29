"""Pydantic v2 schemas for staff account admin and the audit log reader.

Staff payloads never carry password material: the create request accepts
an initial password (hashed immediately, never stored or echoed in clear)
and every response shape below is password-free by construction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import password_policy_error

StaffRole = Literal["ADMIN", "ME_READONLY"]
StaffStatus = Literal["active", "suspended"]


class StaffOut(BaseModel):
    """One staff account — no password material, ever."""

    id: str
    email: str
    role: StaffRole
    status: StaffStatus
    mfa_enabled: bool
    created_at_utc: datetime


class StaffCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=255)
    role: StaffRole
    # Same policy as self-service password change (one policy, one phrasing).
    initial_password: str = Field(min_length=10, max_length=255)

    @field_validator("initial_password")
    @classmethod
    def _initial_password_policy(cls, value: str) -> str:
        error = password_policy_error(value)
        if error is not None:
            raise ValueError(error)
        return value


class StaffPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: StaffRole | None = None
    is_active: bool | None = None


class AuditLogOut(BaseModel):
    """One audit trail row — the /admin/audit reader shape."""

    id: str
    occurred_at_utc: datetime
    actor_email: str
    actor_role: str
    action: str
    target: str | None
    detail: dict[str, Any] | None
