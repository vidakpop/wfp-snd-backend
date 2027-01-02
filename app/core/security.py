"""JWT device tokens, admin auth (Argon2id) and RBAC dependencies.

Roles: ADMIN, ME_READONLY, DEVICE. Per-device JWTs are checked against the
tablet_devices.revoked flag; a revoked (lost/stolen) tablet receives
401_REVOKED and the app locks itself on next contact.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session

_ALGO = "HS256"
DEVICE_TOKEN_TTL = timedelta(days=365)
ADMIN_TOKEN_TTL = timedelta(hours=12)

ROLE_ADMIN = "ADMIN"
ROLE_ME_READONLY = "ME_READONLY"
ROLE_DEVICE = "DEVICE"

REVOKED_CODE = "401_REVOKED"

_ph = PasswordHasher()


# ---------------------------------------------------------------- tokens ----
def create_device_token(tablet_device_id: str, *, install_id: str | None = None) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": tablet_device_id,
        "role": ROLE_DEVICE,
        "iat": now,
        "exp": now + DEVICE_TOKEN_TTL,
    }
    if install_id is not None:
        claims["install"] = install_id
    return jwt.encode(claims, settings.device_jwt_secret, algorithm=_ALGO)


def create_admin_token(email: str, role: str) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": email,
        "role": role,
        "iat": now,
        "exp": now + ADMIN_TOKEN_TTL,
    }
    return jwt.encode(claims, settings.admin_jwt_secret, algorithm=_ALGO)


def decode_token(token: str, *, admin: bool = False) -> dict[str, Any]:
    settings = get_settings()
    secret = settings.admin_jwt_secret if admin else settings.device_jwt_secret
    return jwt.decode(token, secret, algorithms=[_ALGO])


# ------------------------------------------------------------- passwords ----
def hash_password(plain: str) -> str:
    return _ph.hash(plain)


def verify_password(hashed: str, plain: str) -> bool:
    try:
        return _ph.verify(hashed, plain)
    except VerifyMismatchError:
        return False


# Admin password policy (auth ticket): >=10 chars, mixed case + a digit.
PASSWORD_MIN_LENGTH = 10


def password_policy_error(plain: str) -> str | None:
    """Violation message for a non-compliant password, or None when it passes.

    Shared by the self-service password change and the staff-create initial
    password so both endpoints enforce (and phrase) one policy.
    """
    if len(plain) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters"
    if not any(c.isupper() for c in plain):
        return "Password must contain at least one uppercase letter"
    if not any(c.islower() for c in plain):
        return "Password must contain at least one lowercase letter"
    if not any(c.isdigit() for c in plain):
        return "Password must contain at least one digit"
    return None


# Constant dummy hash used to equalise login timing for unknown emails so
# the login endpoint does not act as a user-enumeration oracle (the 401 for
# an unknown email then costs the same Argon2id work as a wrong password).
# Computed once at import; never matches a real submitted password.
_DUMMY_PASSWORD_HASH = hash_password("timing-equalisation-only-no-account")


def verify_unknown_account_password(plain: str) -> None:
    """Burn the same Argon2id cost as a real failed login for an unknown
    email. Result is discarded by design."""
    verify_password(_DUMMY_PASSWORD_HASH, plain)


# ----------------------------------------------------------------- RBAC ----
class Principal(BaseModel):
    subject: str
    role: str
    # Set for a tablet that enrolled itself; None for a minted token.
    install_id: str | None = None


def _bearer_token(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
        )
    return auth.split(" ", 1)[1].strip()


async def require_device(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Principal:
    """Validate a tablet's JWT + revocation against the DB.

    Depends on get_session so request.state.db is always set before the
    endpoint body runs (routers read it from there).
    """
    request.state.db = session
    token = _bearer_token(request)
    try:
        claims = decode_token(token)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token"
        ) from exc
    if claims.get("role") != ROLE_DEVICE:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not a device token")

    from app.models import DeviceEnrolment, TabletDevice

    db = session
    device = await db.get(TabletDevice, claims["sub"])
    if device is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown device")
    if device.revoked:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=REVOKED_CODE)
    install_id = claims.get("install")
    if install_id is not None:
        # The id may since have moved to another installation.
        enrolment = await db.get(DeviceEnrolment, install_id)
        if (
            enrolment is None
            or enrolment.status != "approved"
            or enrolment.tablet_device_id != claims["sub"]
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail=REVOKED_CODE
            )
    return Principal(subject=claims["sub"], role=ROLE_DEVICE, install_id=install_id)


def require_admin_role(*roles: str):
    async def dependency(request: Request) -> Principal:
        token = _bearer_token(request)
        try:
            claims = decode_token(token, admin=True)
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid admin token"
            ) from exc
        if claims.get("role") not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role")
        return Principal(subject=claims["sub"], role=str(claims.get("role")))

    return Depends(dependency)


# Signed ack receipts --------------------------------------------------------
def sign_ack_token(
    *, batch_uuid: str, received_at_utc: datetime, accepted: int, deduped: int
) -> str:
    import hashlib
    import hmac

    settings = get_settings()
    message = f"{batch_uuid}|{received_at_utc.isoformat()}|{accepted}|{deduped}".encode()
    return hmac.new(settings.sync_ack_secret.encode(), message, hashlib.sha256).hexdigest()


# ------------------------------------------- admin login lockout (auth ticket) ----
# Pure helpers + constants appended by the backend-auth ticket; nothing above
# this line is modified. The endpoint logic lives in app/api/v1/admin_auth.py.

MAX_FAILED_LOGINS = 5
LOCKOUT_DURATION = timedelta(minutes=15)


def _as_utc(value: datetime) -> datetime:
    """Coerce a possibly naive datetime to aware UTC.

    SQLite (tests) returns naive datetimes for DateTime(timezone=True)
    columns; Postgres (Neon, production) returns aware ones. Comparing an
    aware `now()` against a naive stored value raises TypeError, so stored
    timestamps are normalised here first.
    """
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def is_locked_out(locked_until_utc: datetime | None, *, now: datetime | None = None) -> bool:
    """True while locked_until_utc is in the future (account lockout active)."""
    if locked_until_utc is None:
        return False
    now = now or datetime.now(UTC)
    return _as_utc(locked_until_utc) > now


def lockout_retry_after_seconds(
    locked_until_utc: datetime | None, *, now: datetime | None = None
) -> int:
    """Seconds remaining until the lock expires (0 when no lock / expired)."""
    if locked_until_utc is None:
        return 0
    now = now or datetime.now(UTC)
    return max(0, int((_as_utc(locked_until_utc) - now).total_seconds()))


def next_lockout_until(*, now: datetime | None = None) -> datetime:
    """The locked_until_utc value written when the 5th consecutive failure trips the lock."""
    return (now or datetime.now(UTC)) + LOCKOUT_DURATION


# ------------------------------------------- MFA challenge tokens (auth ticket) ----
# Short-lived, admin-secret-signed JWT that proves "password verified less
# than 5 minutes ago"; the holder must still present a valid TOTP code.
# The purpose claim stops a regular admin token being replayed as a challenge.

MFA_CHALLENGE_PURPOSE = "mfa_challenge"
MFA_CHALLENGE_TTL = timedelta(minutes=5)


def create_mfa_challenge_token(email: str) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": email,
        "purpose": MFA_CHALLENGE_PURPOSE,
        "iat": now,
        "exp": now + MFA_CHALLENGE_TTL,
    }
    return jwt.encode(claims, settings.admin_jwt_secret, algorithm=_ALGO)


# ------------------------------------------- TOTP helpers (auth ticket) ----
TOTP_ISSUER = "WFP SND Admin"


def generate_totp_secret() -> str:
    """Fresh random base32 TOTP secret (pyotp, RFC 4226/6238 compliant)."""
    import pyotp

    return pyotp.random_base32()


def totp_provisioning_uri(secret: str, email: str) -> str:
    """otpauth:// URI for authenticator apps (QR code payload)."""
    import pyotp

    return pyotp.totp.TOTP(secret).provisioning_uri(name=email, issuer_name=TOTP_ISSUER)


def verify_totp_code(secret: str, code: str) -> bool:
    """Verify a 6-digit TOTP code.

    valid_window=1 tolerates ±30s of clock drift between the admin's phone
    and the server without opening a meaningful brute-force window.
    """
    import pyotp

    return pyotp.totp.TOTP(secret).verify(code.strip(), valid_window=1)
