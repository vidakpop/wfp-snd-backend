"""Admin auth API tests: password login, lockout, /me, MFA-TOTP end-to-end.

Test admins are created directly in the DB (Argon2id hash of a known test
password, ROLE_ADMIN or ME_READONLY) under unique test_auth_* emails and
are deleted in finally blocks — no test rows are left behind.
"""

from __future__ import annotations

import uuid

import pyotp
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_device_token,
    hash_password,
)
from app.models import AdminUser
from tests.conftest import TEST_DEVICE

TEST_PASSWORD = "S3cret-Horse-Battery!"
AUTH = "/api/v1/auth"


def _unique_email() -> str:
    return f"test_auth_{uuid.uuid4().hex[:12]}@onelensmedia.org"


async def _create_admin(
    session_maker: async_sessionmaker[AsyncSession], email: str, role: str = ROLE_ADMIN
) -> None:
    async with session_maker() as s:
        s.add(AdminUser(email=email, password_hash=hash_password(TEST_PASSWORD), role=role))
        await s.commit()


async def _delete_admin(session_maker: async_sessionmaker[AsyncSession], email: str) -> None:
    async with session_maker() as s:
        await s.execute(delete(AdminUser).where(AdminUser.email == email))
        await s.commit()


async def _get_admin(session_maker: async_sessionmaker[AsyncSession], email: str) -> AdminUser:
    async with session_maker() as s:
        user = await s.scalar(select(AdminUser).where(AdminUser.email == email))
        assert user is not None
        return user


def _bad_code(totp: pyotp.TOTP) -> str:
    """A 6-digit code guaranteed invalid right now (at most 3 codes can pass
    with valid_window=1, so one of these 10 candidates always fails)."""
    for digit in range(10):
        candidate = str(digit) * 6
        if not totp.verify(candidate, valid_window=1):
            return candidate
    raise AssertionError("unreachable: every candidate code was valid")


# ------------------------------------------------------------------ login ----
async def test_login_rejects_bad_password_and_counts_failure(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
):
    email = _unique_email()
    await _create_admin(session_maker, email)
    try:
        r = await client.post(f"{AUTH}/login", json={"email": email, "password": "wrong"})
        assert r.status_code == 401
        assert (await _get_admin(session_maker, email)).failed_login_count == 1

        # Unknown email: same 401, no user enumeration.
        r = await client.post(
            f"{AUTH}/login", json={"email": "nobody@onelensmedia.org", "password": "x"}
        )
        assert r.status_code == 401
    finally:
        await _delete_admin(session_maker, email)


async def test_login_success_returns_token_and_me_reflects_it(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
):
    email = _unique_email()
    await _create_admin(session_maker, email)
    try:
        r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["email"] == email
        assert body["role"] == ROLE_ADMIN
        assert body["mfa_enabled"] is False
        assert "challenge_token" not in body
        headers = {"authorization": f"Bearer {body['token']}"}

        # Success resets the failure counter.
        assert (await _get_admin(session_maker, email)).failed_login_count == 0

        r = await client.get(f"{AUTH}/me", headers=headers)
        assert r.status_code == 200
        assert r.json() == {"email": email, "role": ROLE_ADMIN, "mfa_enabled": False}

        # /me without a token, with garbage, and with a DEVICE token → 401.
        assert (await client.get(f"{AUTH}/me")).status_code == 401
        r = await client.get(f"{AUTH}/me", headers={"authorization": "Bearer garbage"})
        assert r.status_code == 401
        device_token = create_device_token(TEST_DEVICE)
        r = await client.get(f"{AUTH}/me", headers={"authorization": f"Bearer {device_token}"})
        assert r.status_code == 401
    finally:
        await _delete_admin(session_maker, email)


# ----------------------------------------------------------------- lockout ----
async def test_lockout_after_five_failures(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
):
    email = _unique_email()
    await _create_admin(session_maker, email)
    try:
        for _ in range(5):
            r = await client.post(f"{AUTH}/login", json={"email": email, "password": "nope"})
            assert r.status_code == 401

        # 5th failure tripped the lock: even the CORRECT password is now
        # rejected with 423 (Argon2 verification is skipped while locked).
        r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
        assert r.status_code == 423
        detail = r.json()["detail"]
        assert detail["retry_after_seconds"] > 0
        assert detail["locked_until_utc"]
        assert r.headers["retry-after"] == str(detail["retry_after_seconds"])

        user = await _get_admin(session_maker, email)
        assert user.failed_login_count == 0  # counter reset when the lock was set
        assert user.locked_until_utc is not None
    finally:
        await _delete_admin(session_maker, email)


# --------------------------------------------------------------------- MFA ----
async def test_mfa_enroll_verify_challenge_end_to_end(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
):
    email = _unique_email()
    await _create_admin(session_maker, email)
    try:
        # Enroll is guarded: no token → 401.
        assert (await client.post(f"{AUTH}/mfa/enroll")).status_code == 401

        r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
        assert r.status_code == 200
        headers = {"authorization": f"Bearer {r.json()['token']}"}

        # Enroll → secret + otpauth URI; secret stored but MFA NOT yet enabled.
        r = await client.post(f"{AUTH}/mfa/enroll", headers=headers)
        assert r.status_code == 200, r.text
        secret = r.json()["secret"]
        uri = r.json()["otpauth_uri"]
        assert pyotp.parse_uri(uri).secret == secret  # QR payload matches the secret
        assert (await _get_admin(session_maker, email)).mfa_enabled is False

        # Enabling not finished → password login still returns a plain token.
        r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
        assert r.status_code == 200
        assert r.json()["mfa_enabled"] is False

        # Verify with a wrong code → 401, MFA still disabled.
        totp = pyotp.TOTP(secret)
        r = await client.post(f"{AUTH}/mfa/verify", headers=headers, json={"code": _bad_code(totp)})
        assert r.status_code == 401
        assert (await _get_admin(session_maker, email)).mfa_enabled is False

        # Verify with the live code → MFA enabled, enrollment timestamp set.
        r = await client.post(f"{AUTH}/mfa/verify", headers=headers, json={"code": totp.now()})
        assert r.status_code == 200
        assert r.json()["mfa_enabled"] is True
        user = await _get_admin(session_maker, email)
        assert user.mfa_enrolled_at_utc is not None

        # Login now demands the second factor: no token, only a challenge.
        r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
        assert r.status_code == 200
        assert r.json()["mfa_required"] is True
        assert "token" not in r.json()
        challenge_token = r.json()["challenge_token"]

        # A regular admin token is NOT a challenge token (purpose claim).
        r = await client.post(
            f"{AUTH}/mfa/challenge",
            json={"challenge_token": headers["authorization"].split(" ")[1], "code": totp.now()},
        )
        assert r.status_code == 401
        # Garbage challenge token → 401.
        r = await client.post(
            f"{AUTH}/mfa/challenge", json={"challenge_token": "garbage", "code": totp.now()}
        )
        assert r.status_code == 401
        # Valid challenge, wrong code → 401.
        r = await client.post(
            f"{AUTH}/mfa/challenge",
            json={"challenge_token": challenge_token, "code": _bad_code(totp)},
        )
        assert r.status_code == 401

        # Valid challenge + live code → full admin token carrying mfa_enabled.
        r = await client.post(
            f"{AUTH}/mfa/challenge",
            json={"challenge_token": challenge_token, "code": totp.now()},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["email"] == email
        assert body["role"] == ROLE_ADMIN
        assert body["mfa_enabled"] is True

        r = await client.get(f"{AUTH}/me", headers={"authorization": f"Bearer {body['token']}"})
        assert r.status_code == 200
        assert r.json()["mfa_enabled"] is True
    finally:
        await _delete_admin(session_maker, email)


# --------------------------------------------------------------- role guards ----
async def test_me_accepts_readonly_but_mfa_enroll_requires_admin(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
):
    email = _unique_email()
    await _create_admin(session_maker, email, role=ROLE_ME_READONLY)
    try:
        r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
        assert r.status_code == 200
        assert r.json()["role"] == ROLE_ME_READONLY
        headers = {"authorization": f"Bearer {r.json()['token']}"}

        r = await client.get(f"{AUTH}/me", headers=headers)
        assert r.status_code == 200
        assert r.json()["role"] == ROLE_ME_READONLY

        r = await client.post(f"{AUTH}/mfa/enroll", headers=headers)
        assert r.status_code == 403  # insufficient role
    finally:
        await _delete_admin(session_maker, email)


# ------------------------------------------------------------------ logout ----
async def test_logout_is_stateless(client: AsyncClient):
    r = await client.post(f"{AUTH}/logout")
    assert r.status_code == 200
    assert "detail" in r.json()
