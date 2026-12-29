"""Excel export endpoints — real workbooks on the isolated database."""
from __future__ import annotations

import io

import pytest
import pytest_asyncio
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import ROLE_ADMIN, ROLE_ME_READONLY, create_admin_token
from app.models import Cohort, Community, Participant

COMM = "COM-TST-001"
COHORT = "GRP-TST-001"
PART = "PBW-TST-0001"


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token('admin@test.org', ROLE_ADMIN)}"
    }


@pytest.fixture
def me_headers() -> dict[str, str]:
    return {
        "authorization": (
            f"Bearer {create_admin_token('me@test.org', ROLE_ME_READONLY)}"
        )
    }


@pytest_asyncio.fixture
async def seeded(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as session:
        community = Community(community_code=COMM, display_name="Test Community")
        session.add(community)
        await session.flush()
        cohort = Cohort(
            group_code=COHORT,
            community_id=community.id,
            audience="PBW",
            cohort_name="Test PBW cohort",
        )
        session.add(cohort)
        await session.flush()
        session.add(
            Participant(
                participant_code=PART,
                cohort_id=cohort.id,
                preferred_language="samburu",
                active=True,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_wfp_simplified_workbook(client, seeded, admin_headers) -> None:
    r = await client.get("/api/v1/reports/wfp-simplified.xlsx", headers=admin_headers)
    assert r.status_code == 200
    assert "spreadsheetml" in r.headers["content-type"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Monthly summary", "Participant log"]
    log = wb["Participant log"]
    codes = [log.cell(row=row, column=1).value for row in range(3, log.max_row + 1)]
    assert PART in codes
    # Codes only — no PII columns in the header row.
    header = [log.cell(row=2, column=c).value for c in range(1, log.max_column + 1)]
    assert "pin" not in [str(h).lower() for h in header]
    assert not any("phone" in str(h).lower() for h in header)


@pytest.mark.asyncio
async def test_me_comprehensive_workbook(client, seeded, admin_headers) -> None:
    r = await client.get("/api/v1/reports/me-comprehensive.xlsx", headers=admin_headers)
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == [
        "Communities",
        "Cohorts",
        "Facilitators",
        "Participants",
        "Devices",
        "Alerts",
        "Alert events",
    ]
    cohorts = wb["Cohorts"]
    group_codes = [
        cohorts.cell(row=row, column=1).value for row in range(3, cohorts.max_row + 1)
    ]
    assert COHORT in group_codes


@pytest.mark.asyncio
async def test_exports_open_to_me_readonly(
    client, seeded, me_headers
) -> None:
    for path in ("/api/v1/reports/wfp-simplified.xlsx", "/api/v1/reports/me-comprehensive.xlsx"):
        r = await client.get(path, headers=me_headers)
        assert r.status_code == 200, path


@pytest.mark.asyncio
async def test_exports_require_auth(client) -> None:
    r = await client.get("/api/v1/reports/wfp-simplified.xlsx")
    assert r.status_code == 401
