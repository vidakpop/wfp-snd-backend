"""Pydantic v2 request/response models for the admin auth API.

Login is a two-shaped response: a plain token when the account has no MFA,
or an MFA challenge token when it does — hence the union response model on
POST /login in app/api/v1/admin_auth.py.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import password_policy_error


class AdminLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=255)


class MfaChallengeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    challenge_token: str = Field(min_length=1)
    code: str = Field(min_length=6, max_length=8)


class MfaVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=6, max_length=8)


class AdminLoginResponse(BaseModel):
    """Full admin session (token issued: password-only or password+TOTP)."""

    token: str
    email: str
    role: str
    mfa_enabled: bool


class MfaRequiredResponse(BaseModel):
    """Password verified but the account has MFA: a TOTP code is required."""

    mfa_required: bool = True
    challenge_token: str


class MfaEnrollResponse(BaseModel):
    """TOTP secret + otpauth:// URI (QR payload) — secret stored, NOT yet enabled."""

    secret: str
    otpauth_uri: str


class MfaStatusResponse(BaseModel):
    mfa_enabled: bool


class AdminMeResponse(BaseModel):
    email: str
    role: str
    mfa_enabled: bool


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=255)
    new_password: str = Field(min_length=10, max_length=255)

    # Policy (>=10 chars, upper + lower + digit) checked here so a weak
    # new password is a 422 before any Argon2id work happens.
    @field_validator("new_password")
    @classmethod
    def _new_password_policy(cls, value: str) -> str:
        error = password_policy_error(value)
        if error is not None:
            raise ValueError(error)
        return value


class PasswordChangeResponse(BaseModel):
    status: Literal["ok"]


class LogoutResponse(BaseModel):
    detail: str
