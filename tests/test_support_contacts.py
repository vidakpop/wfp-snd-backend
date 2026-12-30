"""Support contacts — the offline help directory (admin-controlled).

Institutional service numbers the tablet dials (not participant PII —
phone stored in full). Scope validation is the critical behaviour:
community-scoped contacts must reference a real community (422 naming
it), global contacts reject a community_code. Writes ADMIN-only and
audited; retire via status, delete is a plain hard delete (the audit
row is the ledger).
"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import Community

ADMIN_API = "/api/v1/admin"


def _admin_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"}


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as s:
        s.add(
            Community(
                community_code="COM-TST",
                display_name="Test Community",
                subcounty="Samburu Central",
                ward="Maralal",
                default_language="samburu",
                active=True,
            )
        )
        await s.commit()


def _body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "contact_id": "SUP-TST",
        "role": "Community Health Promoter - Maralal",
        "scope_type": "global",
        "community_code": None,
        "phone": "+254700000001",
        "escalation_phone": None,
        "languages": ["samburu"],
        "operating_hours": "Mon-Fri 08:00-17:00",
        "display_priority": 10,
    }
    body.update(overrides)
    return body


async def test_directory_starts_empty_and_lists_in_display_order(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.get(f"{ADMIN_API}/support-contacts", headers=_admin_headers())
    assert res.status_code == 200
    assert res.json() == []

    await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(contact_id="SUP-B", display_priority=20),
    )
    await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(contact_id="SUP-A", display_priority=10),
    )
    listed = await client.get(f"{ADMIN_API}/support-contacts", headers=_admin_headers())
    assert [r["contact_id"] for r in listed.json()] == ["SUP-A", "SUP-B"]


async def test_add_contact_roundtrip_and_409(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.post(
        f"{ADMIN_API}/support-contacts", headers=_admin_headers(), json=_body()
    )
    assert res.status_code == 201
    body = res.json()
    assert body["contact_id"] == "SUP-TST"
    assert body["scope_type"] == "global"
    assert body["status"] == "active"
    assert body["languages"] == ["samburu"]

    clash = await client.post(
        f"{ADMIN_API}/support-contacts", headers=_admin_headers(), json=_body()
    )
    assert clash.status_code == 409

    bad_phone = await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(contact_id="SUP-PH", phone="not a phone"),
    )
    assert bad_phone.status_code == 422


async def test_scope_validation(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    # community scope without a community → 422
    missing = await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(scope_type="community", community_code=None),
    )
    assert missing.status_code == 422
    assert "needs community_code" in missing.json()["detail"]

    # community scope with an unknown community → 422 naming it
    unknown = await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(scope_type="community", community_code="COM-NOPE"),
    )
    assert unknown.status_code == 422
    assert "does not exist" in unknown.json()["detail"]

    # global scope with a stray community_code → 422
    stray = await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(scope_type="global", community_code="COM-TST"),
    )
    assert stray.status_code == 422

    # a real community scope is accepted and echoed back
    ok = await client.post(
        f"{ADMIN_API}/support-contacts",
        headers=_admin_headers(),
        json=_body(scope_type="community", community_code="COM-TST"),
    )
    assert ok.status_code == 201
    assert ok.json()["community_code"] == "COM-TST"

    # scope filter works
    scoped = await client.get(
        f"{ADMIN_API}/support-contacts",
        params={"community": "COM-TST"},
        headers=_admin_headers(),
    )
    assert [r["contact_id"] for r in scoped.json()] == ["SUP-TST"]
    globals_only = await client.get(
        f"{ADMIN_API}/support-contacts",
        params={"scope": "global"},
        headers=_admin_headers(),
    )
    assert all(r["scope_type"] == "global" for r in globals_only.json())


async def test_patch_and_retire(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    await client.post(
        f"{ADMIN_API}/support-contacts", headers=_admin_headers(), json=_body()
    )
    res = await client.patch(
        f"{ADMIN_API}/support-contacts/SUP-TST",
        headers=_admin_headers(),
        json={"role": "Renamed role", "status": "inactive", "display_priority": 5},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["role"] == "Renamed role"
    assert body["status"] == "inactive"
    assert body["display_priority"] == 5

    empty = await client.patch(
        f"{ADMIN_API}/support-contacts/SUP-TST", headers=_admin_headers(), json={}
    )
    assert empty.status_code == 422

    missing = await client.patch(
        f"{ADMIN_API}/support-contacts/SUP-GHOST",
        headers=_admin_headers(),
        json={"role": "Ghost"},
    )
    assert missing.status_code == 404


async def test_delete_contact(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    await client.post(
        f"{ADMIN_API}/support-contacts", headers=_admin_headers(), json=_body()
    )
    ok = await client.delete(
        f"{ADMIN_API}/support-contacts/SUP-TST", headers=_admin_headers()
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["entity"] == "support_contact"
    assert body["deleted"] is True

    gone = await client.get(f"{ADMIN_API}/support-contacts", headers=_admin_headers())
    assert gone.json() == []

    missing = await client.delete(
        f"{ADMIN_API}/support-contacts/SUP-TST", headers=_admin_headers()
    )
    assert missing.status_code == 404


async def test_readonly_role_can_read_but_not_write(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    listed = await client.get(f"{ADMIN_API}/support-contacts", headers=_me_headers())
    assert listed.status_code == 200

    denied = await client.post(
        f"{ADMIN_API}/support-contacts", headers=_me_headers(), json=_body()
    )
    assert denied.status_code == 403

    await client.post(
        f"{ADMIN_API}/support-contacts", headers=_admin_headers(), json=_body()
    )
    denied_patch = await client.patch(
        f"{ADMIN_API}/support-contacts/SUP-TST",
        headers=_me_headers(),
        json={"role": "Hacked"},
    )
    assert denied_patch.status_code == 403
    denied_delete = await client.delete(
        f"{ADMIN_API}/support-contacts/SUP-TST", headers=_me_headers()
    )
    assert denied_delete.status_code == 403
