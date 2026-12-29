"""Pydantic v2 request/response models for the admin auth API.

Login is a two-shaped response: a plain token when the account has no MFA,
or an MFA challenge token when it does — hence the union response model on
POST /login in app/api/v1/admin_auth.py.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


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


class LogoutResponse(BaseModel):
    detail: str
