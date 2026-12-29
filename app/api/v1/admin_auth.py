"""Admin staff authentication (login / me / MFA-TOTP). Owned by the
backend-auth ticket — fill in this module only.

Endpoint map (router prefix /auth, mounted at /api/v1/auth):
- POST /login          public                password login → token or MFA challenge
- POST /mfa/challenge public*               *challenge_token + TOTP code → token
- POST /mfa/enroll     require_admin_role(ADMIN)    provision own TOTP secret (not enabled)
- POST /mfa/verify     require_admin_role(ADMIN)    confirm code → enable own MFA
- GET  /me             require_admin_role(ADMIN, ME_READONLY)
- POST /logout         public                stateless JWT; the client discards it

Login hardening: Argon2id verification is skipped entirely while the account
is locked; the 5th consecutive failure sets a 15-minute lock and resets the
counter so the next window gets fresh attempts.
"""

from __future__ import annotations

from datetime import UTC, datetime

import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    MAX_FAILED_LOGINS,
    MFA_CHALLENGE_PURPOSE,
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    create_admin_token,
    create_mfa_challenge_token,
    decode_token,
    generate_totp_secret,
    is_locked_out,
    lockout_retry_after_seconds,
    next_lockout_until,
    require_admin_role,
    totp_provisioning_uri,
    verify_password,
    verify_totp_code,
    verify_unknown_account_password,
)
from app.models import AdminUser
from app.schemas.admin_auth import (
    AdminLoginRequest,
    AdminLoginResponse,
    AdminMeResponse,
    LogoutResponse,
    MfaChallengeRequest,
    MfaEnrollResponse,
    MfaRequiredResponse,
    MfaStatusResponse,
    MfaVerifyRequest,
)

router = APIRouter(prefix="/auth", tags=["admin-auth"])


async def _get_admin(db: AsyncSession, email: str) -> AdminUser | None:
    return await db.scalar(select(AdminUser).where(AdminUser.email == email))


@router.post("/login", response_model=AdminLoginResponse | MfaRequiredResponse)
async def admin_login(
    body: AdminLoginRequest,
    db: AsyncSession = Depends(get_session),
) -> AdminLoginResponse | MfaRequiredResponse:
    """Password login. 200 token (no MFA) / 200 MFA challenge (MFA enabled);
    401 bad credentials; 423 locked with retry-after info (Argon2 skipped)."""
    email = body.email.strip().lower()
    user = await _get_admin(db, email)
    if user is None:
        # Equalise timing with the known-email wrong-password path so the
        # endpoint is not a user-enumeration oracle (same Argon2id cost).
        verify_unknown_account_password(body.password)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    # Locked account: refuse before touching Argon2 (no work for an attacker
    # to make the server do while the lock is active).
    if is_locked_out(user.locked_until_utc):
        retry_after = lockout_retry_after_seconds(user.locked_until_utc)
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail={
                "message": "Account locked after repeated failed logins",
                "locked_until_utc": user.locked_until_utc.isoformat(),
                "retry_after_seconds": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )

    if not verify_password(user.password_hash, body.password):
        user.failed_login_count += 1
        if user.failed_login_count >= MAX_FAILED_LOGINS:
            user.locked_until_utc = next_lockout_until()
            user.failed_login_count = 0  # fresh window once the lock expires
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    # Password verified: clear any stale failure state.
    user.failed_login_count = 0
    user.locked_until_utc = None
    await db.commit()

    if user.mfa_enabled:
        if not user.mfa_secret:
            # Corrupt state — refuse rather than silently downgrading security.
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="MFA enabled but no secret stored — contact operations",
            )
        return MfaRequiredResponse(challenge_token=create_mfa_challenge_token(user.email))

    return AdminLoginResponse(
        token=create_admin_token(user.email, user.role),
        email=user.email,
        role=user.role,
        mfa_enabled=False,
    )


@router.post("/mfa/challenge", response_model=AdminLoginResponse)
async def mfa_challenge(
    body: MfaChallengeRequest,
    db: AsyncSession = Depends(get_session),
) -> AdminLoginResponse:
    """Exchange a 5-minute challenge token + valid TOTP code for an admin token."""
    try:
        claims = decode_token(body.challenge_token, admin=True)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid challenge token"
        ) from exc
    # A regular admin token decodes with the same secret; the purpose claim
    # is what makes a challenge token a challenge token.
    if claims.get("purpose") != MFA_CHALLENGE_PURPOSE:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid challenge token"
        )

    user = await _get_admin(db, str(claims.get("sub", "")))
    if user is None or not user.mfa_enabled or not user.mfa_secret:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="MFA not enrolled")

    # A lock set after this challenge was issued (e.g. by password failures)
    # still blocks completion — the lockout is account-wide, not flow-scoped.
    if is_locked_out(user.locked_until_utc):
        retry_after = lockout_retry_after_seconds(user.locked_until_utc)
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail={
                "message": "Account locked after repeated failed logins",
                "locked_until_utc": user.locked_until_utc.isoformat(),
                "retry_after_seconds": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )

    if not verify_totp_code(user.mfa_secret, body.code):
        # Failed MFA attempts count toward the same account lockout as
        # password failures: an attacker holding a captured challenge token
        # gets the same 5-attempt ceiling as one brute-forcing the password,
        # instead of unlimited 6-digit guesses.
        user.failed_login_count += 1
        if user.failed_login_count >= MAX_FAILED_LOGINS:
            user.locked_until_utc = next_lockout_until()
            user.failed_login_count = 0  # fresh window once the lock expires
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid MFA code")

    # MFA verified: clear any stale failure state (same as password login).
    user.failed_login_count = 0
    user.locked_until_utc = None
    await db.commit()

    return AdminLoginResponse(
        token=create_admin_token(user.email, user.role),
        email=user.email,
        role=user.role,
        mfa_enabled=True,
    )


@router.post("/mfa/enroll", response_model=MfaEnrollResponse)
async def mfa_enroll(
    principal: Principal = require_admin_role(ROLE_ADMIN),
    db: AsyncSession = Depends(get_session),
) -> MfaEnrollResponse:
    """Provision a TOTP secret + otpauth:// URI for the CALLER's own account.

    The secret is stored but MFA stays disabled until /mfa/verify confirms
    the authenticator generates matching codes. Re-enrolling an account that
    already has MFA enabled is refused (that is an operator-driven recovery
    flow, not a self-service one).
    """
    user = await _get_admin(db, principal.subject)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown admin account"
        )
    if user.mfa_enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="MFA already enabled for this account"
        )

    secret = generate_totp_secret()
    user.mfa_secret = secret
    await db.commit()
    return MfaEnrollResponse(secret=secret, otpauth_uri=totp_provisioning_uri(secret, user.email))


@router.post("/mfa/verify", response_model=MfaStatusResponse)
async def mfa_verify(
    body: MfaVerifyRequest,
    principal: Principal = require_admin_role(ROLE_ADMIN),
    db: AsyncSession = Depends(get_session),
) -> MfaStatusResponse:
    """Confirm a code from the enrolled secret → flip mfa_enabled on."""
    user = await _get_admin(db, principal.subject)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown admin account"
        )
    if not user.mfa_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No MFA enrollment in progress"
        )

    if not verify_totp_code(user.mfa_secret, body.code):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid MFA code")

    user.mfa_enabled = True
    user.mfa_enrolled_at_utc = datetime.now(UTC)
    await db.commit()
    return MfaStatusResponse(mfa_enabled=True)


@router.get("/me", response_model=AdminMeResponse)
async def admin_me(
    principal: Principal = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY),
    db: AsyncSession = Depends(get_session),
) -> AdminMeResponse:
    """Identity introspection for any authenticated admin role (DB is the
    source of truth — mfa_enabled is not a token claim)."""
    user = await _get_admin(db, principal.subject)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown admin account"
        )
    return AdminMeResponse(email=user.email, role=user.role, mfa_enabled=user.mfa_enabled)


@router.post("/logout", response_model=LogoutResponse)
async def admin_logout() -> LogoutResponse:
    """Stateless JWTs: there is no server session to destroy. The client
    discards the token; server-side revocation is a future hardening item."""
    return LogoutResponse(detail="Logged out — discard the token client-side.")
