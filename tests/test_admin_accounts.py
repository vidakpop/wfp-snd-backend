"""Admin accounts: password change, staff CRUD, audit log capture + reader.

Isolated per-test database (conftest) — no Neon mutation. Admin actors are
created directly in the DB (Argon2id hash of a known test password) under
unique test_accounts_* emails; login goes through the real /auth/login.
"""

from __future__ import annotations

import uuid

import pyotp
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_admin_token,
    create_device_token,
    hash_password,
    verify_password,
)
from app.models import AdminUser, AuditLog
from tests.conftest import TEST_DEVICE

TEST_PASSWORD = "S3cret-Horse-Battery!"
NEW_PASSWORD = "Fresh-Rotate-2027x"
STAFF_INITIAL_PASSWORD = "Initial-Pass-2026"
AUTH = "/api/v1/auth"
ADMIN_API = "/api/v1/admin"
REPORTS = "/api/v1/reports"


def _unique_email(prefix: str = "test_accounts") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}@onelensmedia.org"


async def _create_admin(
    session_maker: async_sessionmaker[AsyncSession],
    email: str,
    role: str = ROLE_ADMIN,
    password: str = TEST_PASSWORD,
) -> None:
    async with session_maker() as s:
        s.add(AdminUser(email=email, password_hash=hash_password(password), role=role))
        await s.commit()


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict[str, str]:
    r = await client.post(f"{AUTH}/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"authorization": f"Bearer {r.json()['token']}"}


async def _audit_rows(
    session_maker: async_sessionmaker[AsyncSession],
    *actions: str,
) -> list[AuditLog]:
    async with session_maker() as s:
        stmt = select(AuditLog).order_by(AuditLog.occurred_at_utc)
        if actions:
            stmt = stmt.where(AuditLog.action.in_(actions))
        return list((await s.scalars(stmt)).all())


async def _get_admin(
    session_maker: async_sessionmaker[AsyncSession], email: str
) -> AdminUser:
    async with session_maker() as s:
        user = await s.scalar(select(AdminUser).where(AdminUser.email == email))
        assert user is not None
        return user


# ------------------------------------------------------- password change ----


async def test_change_own_password_success_and_audit(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    email = _unique_email()
    await _create_admin(session_maker, email)
    headers = await _login_headers(client, email, TEST_PASSWORD)

    r = await client.post(
        f"{AUTH}/me/password",
        headers=headers,
        json={"current_password": TEST_PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ok"}

    # DB truth: the hash now verifies the NEW password, not the old one.
    user = await _get_admin(session_maker, email)
    assert verify_password(user.password_hash, NEW_PASSWORD)
    assert not verify_password(user.password_hash, TEST_PASSWORD)

    # Audit trail: one PASSWORD_CHANGED row naming the acting account.
    rows = await _audit_rows(session_maker, "PASSWORD_CHANGED")
    assert len(rows) == 1
    assert rows[0].actor_email == email
    assert rows[0].actor_role == ROLE_ADMIN
    assert rows[0].target == email

    # The old password no longer logs in; the new one does.
    r = await client.post(f"{AUTH}/login", json={"email": email, "password": TEST_PASSWORD})
    assert r.status_code == 401
    r = await client.post(f"{AUTH}/login", json={"email": email, "password": NEW_PASSWORD})
    assert r.status_code == 200


async def test_change_password_wrong_current_password(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    email = _unique_email()
    await _create_admin(session_maker, email)
    headers = await _login_headers(client, email, TEST_PASSWORD)

    r = await client.post(
        f"{AUTH}/me/password",
        headers=headers,
        json={"current_password": "not-the-current-password", "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 400
    assert "incorrect" in r.json()["detail"].lower()

    # Nothing changed: hash intact, no audit row.
    user = await _get_admin(session_maker, email)
    assert verify_password(user.password_hash, TEST_PASSWORD)
    assert await _audit_rows(session_maker, "PASSWORD_CHANGED") == []


async def test_change_password_rejects_weak_new_passwords(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    email = _unique_email()
    await _create_admin(session_maker, email)
    headers = await _login_headers(client, email, TEST_PASSWORD)

    weak_passwords = [
        ("Ab1", "characters"),  # too short (schema min_length=10)
        ("alllowercase123", "uppercase"),  # no uppercase
        ("ALLUPPERCASE123", "lowercase"),  # no lowercase
        ("NoDigitsHere-Xy", "digit"),  # no digit
    ]
    for weak, keyword in weak_passwords:
        r = await client.post(
            f"{AUTH}/me/password",
            headers=headers,
            json={"current_password": TEST_PASSWORD, "new_password": weak},
        )
        assert r.status_code == 422, f"{weak!r} should be rejected: {r.text}"
        # Each rejection names the violated policy rule honestly.
        assert keyword in r.text, f"{weak!r}: expected {keyword!r} in {r.text}"

    user = await _get_admin(session_maker, email)
    assert verify_password(user.password_hash, TEST_PASSWORD)
    assert await _audit_rows(session_maker, "PASSWORD_CHANGED") == []


# ------------------------------------------------------------ staff CRUD ----


async def test_staff_create_list_and_initial_login(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    actor_email = _unique_email()
    staff_email = _unique_email("test_staff_created")
    await _create_admin(session_maker, actor_email)
    headers = await _login_headers(client, actor_email, TEST_PASSWORD)

    r = await client.post(
        f"{ADMIN_API}/staff",
        headers=headers,
        json={
            "email": staff_email.upper(),  # normalised to lowercase like login
            "role": ROLE_ME_READONLY,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["email"] == staff_email  # stored lowercased
    assert body["role"] == ROLE_ME_READONLY
    assert body["status"] == "active"
    assert body["mfa_enabled"] is False
    assert body["created_at_utc"]
    # No password material ever echoes back.
    assert not any(k for k in body if "password" in k)

    staff_id = body["id"]

    listing = await client.get(f"{ADMIN_API}/staff", headers=headers)
    assert listing.status_code == 200
    emails = {row["email"] for row in listing.json()}
    assert staff_email in emails
    assert actor_email in emails

    # The created account can log in with its initial password.
    r = await client.post(
        f"{AUTH}/login", json={"email": staff_email, "password": STAFF_INITIAL_PASSWORD}
    )
    assert r.status_code == 200, r.text
    assert r.json()["role"] == ROLE_ME_READONLY

    # Audit: STAFF_CREATED naming the new account + the role it was given.
    rows = await _audit_rows(session_maker, "STAFF_CREATED")
    assert len(rows) == 1
    assert rows[0].actor_email == actor_email
    assert rows[0].target == staff_email
    assert rows[0].detail == {"role": ROLE_ME_READONLY}

    # Created staff is suspended-able by id; 404 for an unknown id.
    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"is_active": True}
    )
    assert r.status_code == 200  # no-op PATCH is a 200, not an error
    r = await client.patch(
        f"{ADMIN_API}/staff/00000000-0000-0000-0000-000000000000",
        headers=headers,
        json={"role": ROLE_ADMIN},
    )
    assert r.status_code == 404


async def test_staff_role_change_suspend_reactivate_audit(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    actor_email = _unique_email()
    staff_email = _unique_email("test_staff_lifecycle")
    await _create_admin(session_maker, actor_email)
    headers = await _login_headers(client, actor_email, TEST_PASSWORD)

    created = await client.post(
        f"{ADMIN_API}/staff",
        headers=headers,
        json={
            "email": staff_email,
            "role": ROLE_ME_READONLY,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert created.status_code == 201, created.text
    staff_id = created.json()["id"]

    # Role change: ME_READONLY → ADMIN.
    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"role": ROLE_ADMIN}
    )
    assert r.status_code == 200
    assert r.json()["role"] == ROLE_ADMIN
    rows = await _audit_rows(session_maker, "STAFF_ROLE_CHANGED")
    assert len(rows) == 1
    assert rows[0].target == staff_email
    assert rows[0].detail == {"new_role": ROLE_ADMIN}

    # No-op role PATCH: 200, but NO second audit row.
    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"role": ROLE_ADMIN}
    )
    assert r.status_code == 200
    assert len(await _audit_rows(session_maker, "STAFF_ROLE_CHANGED")) == 1

    # Suspend.
    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"is_active": False}
    )
    assert r.status_code == 200
    assert r.json()["status"] == "suspended"
    user = await _get_admin(session_maker, staff_email)
    assert user.is_active is False
    assert len(await _audit_rows(session_maker, "STAFF_SUSPENDED")) == 1

    # Reactivate.
    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"is_active": True}
    )
    assert r.status_code == 200
    assert r.json()["status"] == "active"
    assert len(await _audit_rows(session_maker, "STAFF_REACTIVATED")) == 1

    # Empty PATCH → 422 (nothing editable supplied).
    r = await client.patch(f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={})
    assert r.status_code == 422


async def test_staff_create_duplicate_and_weak_password(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    actor_email = _unique_email()
    staff_email = _unique_email("test_staff_dup")
    await _create_admin(session_maker, actor_email)
    headers = await _login_headers(client, actor_email, TEST_PASSWORD)

    r = await client.post(
        f"{ADMIN_API}/staff",
        headers=headers,
        json={
            "email": staff_email,
            "role": ROLE_ME_READONLY,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert r.status_code == 201

    # Duplicate email → 409, honest message.
    r = await client.post(
        f"{ADMIN_API}/staff",
        headers=headers,
        json={
            "email": staff_email,
            "role": ROLE_ADMIN,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert r.status_code == 409
    assert staff_email in r.json()["detail"]

    # Weak initial passwords → 422 (same policy as password change).
    for weak in ("short1A", "alllowercase123", "ALLUPPERCASE123", "NoDigitsHere-Xy"):
        r = await client.post(
            f"{ADMIN_API}/staff",
            headers=headers,
            json={
                "email": _unique_email(),
                "role": ROLE_ME_READONLY,
                "initial_password": weak,
            },
        )
        assert r.status_code == 422, f"{weak!r} should be rejected: {r.text}"

    # Only the one successful create was audited.
    assert len(await _audit_rows(session_maker, "STAFF_CREATED")) == 1


async def test_staff_cannot_change_own_role_or_suspend_self(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    actor_email = _unique_email()
    await _create_admin(session_maker, actor_email)
    headers = await _login_headers(client, actor_email, TEST_PASSWORD)

    listing = await client.get(f"{ADMIN_API}/staff", headers=headers)
    own_id = next(row["id"] for row in listing.json() if row["email"] == actor_email)

    r = await client.patch(
        f"{ADMIN_API}/staff/{own_id}", headers=headers, json={"role": ROLE_ME_READONLY}
    )
    assert r.status_code == 422
    assert "own" in r.json()["detail"].lower()

    r = await client.patch(
        f"{ADMIN_API}/staff/{own_id}", headers=headers, json={"is_active": False}
    )
    assert r.status_code == 422

    # Self-protection left the actor untouched: still ADMIN, still active.
    user = await _get_admin(session_maker, actor_email)
    assert user.role == ROLE_ADMIN
    assert user.is_active is True
    assert await _audit_rows(
        session_maker, "STAFF_ROLE_CHANGED", "STAFF_SUSPENDED", "STAFF_REACTIVATED"
    ) == []


async def test_suspended_staff_cannot_login_until_reactivated(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    actor_email = _unique_email()
    staff_email = _unique_email("test_staff_susplogin")
    await _create_admin(session_maker, actor_email)
    headers = await _login_headers(client, actor_email, TEST_PASSWORD)

    created = await client.post(
        f"{ADMIN_API}/staff",
        headers=headers,
        json={
            "email": staff_email,
            "role": ROLE_ME_READONLY,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert created.status_code == 201
    staff_id = created.json()["id"]

    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"is_active": False}
    )
    assert r.status_code == 200

    # Correct credentials, suspended account → 403 (not a credential failure).
    r = await client.post(
        f"{AUTH}/login", json={"email": staff_email, "password": STAFF_INITIAL_PASSWORD}
    )
    assert r.status_code == 403
    assert "suspended" in r.json()["detail"].lower()

    # Reactivation restores login.
    r = await client.patch(
        f"{ADMIN_API}/staff/{staff_id}", headers=headers, json={"is_active": True}
    )
    assert r.status_code == 200
    r = await client.post(
        f"{AUTH}/login", json={"email": staff_email, "password": STAFF_INITIAL_PASSWORD}
    )
    assert r.status_code == 200


# -------------------------------------------------------- audit reader ------


async def test_audit_reader_pagination_newest_first(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    actor_email = _unique_email()
    staff_email = _unique_email("test_staff_page")
    await _create_admin(session_maker, actor_email)
    headers = await _login_headers(client, actor_email, TEST_PASSWORD)

    created = await client.post(
        f"{ADMIN_API}/staff",
        headers=headers,
        json={
            "email": staff_email,
            "role": ROLE_ME_READONLY,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert created.status_code == 201
    r = await client.patch(
        f"{ADMIN_API}/staff/{created.json()['id']}",
        headers=headers,
        json={"is_active": False},
    )
    assert r.status_code == 200

    # Trail (oldest → newest): LOGIN_SUCCESS, STAFF_CREATED, STAFF_SUSPENDED.
    page1 = await client.get(f"{ADMIN_API}/audit", headers=headers, params={"limit": 2})
    assert page1.status_code == 200
    rows1 = page1.json()
    assert [row["action"] for row in rows1] == ["STAFF_SUSPENDED", "STAFF_CREATED"]
    for row in rows1:
        assert set(row) == {
            "id",
            "occurred_at_utc",
            "actor_email",
            "actor_role",
            "action",
            "target",
            "detail",
        }

    page2 = await client.get(
        f"{ADMIN_API}/audit", headers=headers, params={"limit": 2, "offset": 2}
    )
    rows2 = page2.json()
    assert [row["action"] for row in rows2] == ["LOGIN_SUCCESS"]
    assert {row["id"] for row in rows1}.isdisjoint({row["id"] for row in rows2})

    # Bounds: limit must be 1..200.
    assert (
        await client.get(f"{ADMIN_API}/audit", headers=headers, params={"limit": 0})
    ).status_code == 422
    assert (
        await client.get(f"{ADMIN_API}/audit", headers=headers, params={"limit": 201})
    ).status_code == 422
    assert (
        await client.get(f"{ADMIN_API}/audit", headers=headers, params={"offset": -1})
    ).status_code == 422


async def test_audit_reader_rbac_readonly_reads_but_never_writes(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    admin_headers = {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }
    me_headers = {
        "authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"
    }

    # ME_READONLY can read the audit trail...
    r = await client.get(f"{ADMIN_API}/audit", headers=me_headers)
    assert r.status_code == 200
    assert r.json() == []

    # ...but staff administration is ADMIN-only (403, not 401: role known).
    assert (await client.get(f"{ADMIN_API}/staff", headers=me_headers)).status_code == 403
    r = await client.post(
        f"{ADMIN_API}/staff",
        headers=me_headers,
        json={
            "email": _unique_email(),
            "role": ROLE_ME_READONLY,
            "initial_password": STAFF_INITIAL_PASSWORD,
        },
    )
    assert r.status_code == 403
    assert await _audit_rows(session_maker, "STAFF_CREATED") == []

    # ADMIN can read the trail too.
    assert (await client.get(f"{ADMIN_API}/audit", headers=admin_headers)).status_code == 200


async def test_admin_account_endpoints_require_auth(client: AsyncClient) -> None:
    # No token → 401 across every new endpoint.
    assert (
        await client.post(
            f"{AUTH}/me/password",
            json={"current_password": "x", "new_password": "Whatever-123"},
        )
    ).status_code == 401
    assert (await client.get(f"{ADMIN_API}/staff")).status_code == 401
    assert (
        await client.post(
            f"{ADMIN_API}/staff",
            json={"email": "a@b.co", "role": ROLE_ADMIN, "initial_password": "Whatever-123"},
        )
    ).status_code == 401
    assert (await client.get(f"{ADMIN_API}/audit")).status_code == 401

    # Garbage and device tokens are not admin tokens either.
    assert (
        await client.get(f"{ADMIN_API}/audit", headers={"authorization": "Bearer garbage"})
    ).status_code == 401
    device_token = create_device_token(TEST_DEVICE)
    assert (
        await client.get(
            f"{ADMIN_API}/staff", headers={"authorization": f"Bearer {device_token}"}
        )
    ).status_code == 401


# ------------------------------------------------- audit capture (wired) ----


async def test_login_failed_success_logout_audit_records(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    email = _unique_email()
    await _create_admin(session_maker, email)

    # Failed login (known email) → LOGIN_FAILED with the reason in detail.
    r = await client.post(f"{AUTH}/login", json={"email": email, "password": "wrong"})
    assert r.status_code == 401
    rows = await _audit_rows(session_maker, "LOGIN_FAILED")
    assert len(rows) == 1
    assert rows[0].actor_email == email
    assert rows[0].actor_role == ROLE_ADMIN
    assert rows[0].detail == {"reason": "invalid_password"}

    # Failed login (unknown email) → LOGIN_FAILED, actor role honestly UNKNOWN.
    r = await client.post(
        f"{AUTH}/login", json={"email": "nobody@onelensmedia.org", "password": "x"}
    )
    assert r.status_code == 401
    rows = await _audit_rows(session_maker, "LOGIN_FAILED")
    assert len(rows) == 2
    assert rows[1].actor_role == "UNKNOWN"
    assert rows[1].detail == {"reason": "unknown_email"}

    # Successful login → LOGIN_SUCCESS.
    headers = await _login_headers(client, email, TEST_PASSWORD)
    rows = await _audit_rows(session_maker, "LOGIN_SUCCESS")
    assert len(rows) == 1
    assert rows[0].actor_email == email
    assert rows[0].detail == {"mfa": False}

    # Logout with the token → LOGOUT; without a token nothing is recorded.
    assert (await client.post(f"{AUTH}/logout", headers=headers)).status_code == 200
    assert (await client.post(f"{AUTH}/logout")).status_code == 200
    rows = await _audit_rows(session_maker, "LOGOUT")
    assert len(rows) == 1
    assert rows[0].actor_email == email


async def test_mfa_enroll_verify_audit_records(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    email = _unique_email()
    await _create_admin(session_maker, email)
    headers = await _login_headers(client, email, TEST_PASSWORD)

    r = await client.post(f"{AUTH}/mfa/enroll", headers=headers)
    assert r.status_code == 200
    secret = r.json()["secret"]

    r = await client.post(
        f"{AUTH}/mfa/verify", headers=headers, json={"code": pyotp.TOTP(secret).now()}
    )
    assert r.status_code == 200

    enrolled = await _audit_rows(session_maker, "MFA_ENROLLED")
    assert len(enrolled) == 1
    assert enrolled[0].actor_email == email
    assert enrolled[0].target == email
    verified = await _audit_rows(session_maker, "MFA_VERIFIED")
    assert len(verified) == 1
    assert verified[0].actor_email == email


async def test_audit_wiring_across_admin_surfaces(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """One pass over the pre-existing write surfaces: each leaves its
    audit row with the right target/detail."""
    from app.models import AlertRecord, Cohort, Community

    admin_headers = {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }
    comm_code = "COM-AUD-001"
    cohort_code = "GRP-AUD-001"
    alert_code = "ALT-AUD-001"

    # Seed the entities the roster/bulk/alert endpoints need.
    async with session_maker() as s:
        community = Community(community_code=comm_code, display_name="Audit Community")
        s.add(community)
        await s.flush()
        s.add(
            Cohort(
                group_code=cohort_code,
                community_id=community.id,
                audience="MIL",
                cohort_name="Audit cohort",
            )
        )
        s.add(
            AlertRecord(
                alert_code=alert_code,
                severity="warning",
                alert_type="Device overdue for sync",
                title="Audit test alert",
                affected_kind="device",
                affected_ref=TEST_DEVICE,
                status="open",
            )
        )
        await s.commit()

    # Roster writes: community patch + device assignment.
    r = await client.patch(
        f"{ADMIN_API}/communities/{comm_code}",
        headers=admin_headers,
        json={"ward": "Maralal"},
    )
    assert r.status_code == 200
    r = await client.post(
        f"{ADMIN_API}/devices/{TEST_DEVICE}/assignment",
        headers=admin_headers,
        json={"community_code": comm_code},
    )
    assert r.status_code == 200

    # Bulk import: one audit row for the whole import, counts in detail.
    csv = (
        "facilitator_id,staff_reference,community_id,group_id,languages,status,valid_from\n"
        f"FAC-AUD-001,SR-001,{comm_code},{cohort_code},samburu,active,2027-01-01\n"
    )
    r = await client.post(
        f"{ADMIN_API}/facilitators/bulk", headers=admin_headers, json={"csv": csv}
    )
    assert r.status_code == 201, r.text
    assert r.json()["created_count"] == 1

    # Alert lifecycle + device revocation.
    assert (
        await client.post(
            f"{ADMIN_API}/alerts/{alert_code}/acknowledge", headers=admin_headers
        )
    ).status_code == 200
    assert (
        await client.post(
            f"{ADMIN_API}/alerts/{alert_code}/resolve", headers=admin_headers
        )
    ).status_code == 200
    assert (
        await client.post(f"{ADMIN_API}/devices/{TEST_DEVICE}/revoke", headers=admin_headers)
    ).status_code == 200
    assert (
        await client.post(f"{ADMIN_API}/devices/{TEST_DEVICE}/restore", headers=admin_headers)
    ).status_code == 200

    # Report exports (both endpoints).
    assert (
        await client.get(f"{REPORTS}/wfp-simplified.xlsx", headers=admin_headers)
    ).status_code == 200
    assert (
        await client.get(f"{REPORTS}/me-comprehensive.xlsx", headers=admin_headers)
    ).status_code == 200

    expected = {
        "COMMUNITY_PATCHED": (comm_code, {"fields": ["ward"]}),
        "DEVICE_ASSIGNED": (TEST_DEVICE, {"community_code": comm_code, "group_code": None}),
        "BULK_IMPORT": ("facilitators", {"rows": 1, "created": 1, "errors": 0}),
        "ALERT_ACKNOWLEDGED": (alert_code, None),
        "ALERT_RESOLVED": (alert_code, None),
        "DEVICE_REVOKED": (TEST_DEVICE, None),
        "DEVICE_RESTORED": (TEST_DEVICE, None),
    }
    all_rows = await _audit_rows(session_maker)
    by_action: dict[str, list[AuditLog]] = {}
    for row in all_rows:
        by_action.setdefault(row.action, []).append(row)
    for action, (target, detail) in expected.items():
        assert action in by_action, f"{action} missing from audit trail"
        if target is not None:
            assert by_action[action][0].target == target
        if detail is not None:
            assert by_action[action][0].detail == detail

    # Both exports are audited individually.
    assert len(by_action.get("EXPORT_GENERATED", [])) == 2
    assert {row.target for row in by_action["EXPORT_GENERATED"]} == {
        "wfp-simplified.xlsx",
        "me-comprehensive.xlsx",
    }
