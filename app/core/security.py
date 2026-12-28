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
def create_device_token(tablet_device_id: str) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": tablet_device_id,
        "role": ROLE_DEVICE,
        "iat": now,
        "exp": now + DEVICE_TOKEN_TTL,
    }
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


# ----------------------------------------------------------------- RBAC ----
class Principal(BaseModel):
    subject: str
    role: str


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

    from app.models import TabletDevice

    db = session
    device = await db.get(TabletDevice, claims["sub"])
    if device is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown device")
    if device.revoked:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=REVOKED_CODE)
    return Principal(subject=claims["sub"], role=ROLE_DEVICE)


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
