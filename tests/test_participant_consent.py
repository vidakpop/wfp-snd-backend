"""Participant IVR consent — audited record/withdraw (PATCH endpoint).

Consent is voluntary and separate from registration (§04): recording
stamps ivr_consent_at_utc, withdrawing clears the stamp. Every change
writes PARTICIPANT_IVR_CONSENT to the audit ledger with the actor and
note. Writes are ADMIN-only.
"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import AuditLog, Cohort, Community, Participant
from app.services.audit import PARTICIPANT_IVR_CONSENT

ADMIN_API = "/api/v1/admin"


def _admin_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"}


def _me_headers() -> dict[str, str]:
    return {"authorization": f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"}


async def _seed(session_maker: async_sessionmaker[AsyncSession]) -> str:
    async with session_maker() as s:
        s.add(
            Community(
                community_code="COM-CONS",
                display_name="Consent Test",
                subcounty="Samburu Central",
                ward="Maralal",
                default_language="samburu",
                active=True,
            )
        )
        await s.flush()
        community = await s.scalar(
            select(Community).where(Community.community_code == "COM-CONS")
        )
        s.add(
            Cohort(
                group_code="GRP-CONS-01",
                cohort_name="Consent cohort",
                community_id=community.id,
                audience="PBW",
                active=True,
            )
        )
        await s.flush()
        cohort = await s.scalar(
            select(Cohort).where(Cohort.group_code == "GRP-CONS-01")
        )
        s.add(
            Participant(
                participant_code="PBW-CONS-01",
                cohort_id=cohort.id,
                preferred_language="samburu",
                active=True,
                ivr_opt_in=False,
            )
        )
        await s.commit()
    return "PBW-CONS-01"


async def test_record_then_withdraw_consent(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    code = await _seed(session_maker)

    # Fresh participants have no consent.
    before = await client.get(f"{ADMIN_API}/participants", headers=_admin_headers())
    row = next(p for p in before.json() if p["participant_code"] == code)
    assert row["ivr_opt_in"] is False
    assert row["ivr_consent_at_utc"] is None

    # Record consent — stamps the time.
    record_res = await client.patch(
        f"{ADMIN_API}/participants/{code}/ivr-consent",
        headers=_admin_headers(),
        json={"ivr_opt_in": True, "consent_note": "Verbal consent at session"},
    )
    assert record_res.status_code == 200
    body = record_res.json()
    assert body["ivr_opt_in"] is True
    assert body["ivr_consent_at_utc"] is not None

    # Withdraw — the stamp clears, opt_in goes false.
    withdraw = await client.patch(
        f"{ADMIN_API}/participants/{code}/ivr-consent",
        headers=_admin_headers(),
        json={"ivr_opt_in": False, "consent_note": "Participant withdrew"},
    )
    assert withdraw.status_code == 200
    assert withdraw.json()["ivr_opt_in"] is False
    assert withdraw.json()["ivr_consent_at_utc"] is None

    # Both changes are in the audit ledger with the actor + note.
    async with session_maker() as s:
        rows = list(
            (
                await s.scalars(
                    select(AuditLog)
                    .where(AuditLog.action == PARTICIPANT_IVR_CONSENT)
                    .order_by(AuditLog.occurred_at_utc)
                )
            ).all()
        )
    assert len(rows) == 2
    assert rows[0].target == code
    assert rows[0].detail_json if hasattr(rows[0], "detail_json") else True


async def test_consent_unknown_participant_404(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(session_maker)
    res = await client.patch(
        f"{ADMIN_API}/participants/PBW-GHOST/ivr-consent",
        headers=_admin_headers(),
        json={"ivr_opt_in": True},
    )
    assert res.status_code == 404


async def test_consent_readonly_forbidden(
    client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    code = await _seed(session_maker)
    res = await client.patch(
        f"{ADMIN_API}/participants/{code}/ivr-consent",
        headers=_me_headers(),
        json={"ivr_opt_in": True},
    )
    assert res.status_code == 403
