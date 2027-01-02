"""Tablet enrolment: a tablet asks to join, an admin approves it."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class EnrolRequest(BaseModel):
    """Sent on first launch, then repeated to poll and to renew the token."""

    install_id: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    )
    # 256 random bits made on the tablet; only its hash is stored here.
    install_secret: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Android's per-app device id. It survives a reinstall, so it recognises
    # a returning tablet. It is a hint for the admin, never a credential.
    hardware_id: str | None = Field(default=None, max_length=64)
    manufacturer: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=64)
    os_version: str | None = Field(default=None, max_length=32)
    apk_version: str | None = Field(default=None, max_length=32)
    # The id an older build carried, offered so the tablet can keep it.
    claimed_device_id: str | None = Field(default=None, max_length=32)


class EnrolResponse(BaseModel):
    status: Literal["pending", "approved", "rejected", "revoked"]
    # Shown on the tablet and in the admin, to match one to the other.
    code: str
    tablet_device_id: str | None = None
    device_token: str | None = None


class EnrolmentOut(BaseModel):
    install_id: str
    code: str
    hardware_id: str | None
    manufacturer: str | None
    model: str | None
    os_version: str | None
    apk_version: str | None
    requested_at_utc: datetime
    last_contact_at_utc: datetime
    # False for a request left behind by an app that was removed or closed.
    connected: bool
    # The id this tablet had before, when it is recognised.
    known_device_id: str | None


class ApproveEnrolmentRequest(BaseModel):
    facilitator_code: str = Field(min_length=3, max_length=32)
    # Give the tablet an id that already exists; omitted = the next free one.
    tablet_device_id: str | None = Field(default=None, max_length=32)
    # Serial number, IMEI or label, typed by the admin.
    asset_tag: str | None = Field(default=None, max_length=32)
