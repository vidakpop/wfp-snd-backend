"""Admin programme read API — tests against the REAL Neon database.

The rest of the suite runs on an isolated per-test database (in-memory
SQLite locally, PostgreSQL in CI). These tests deliberately target the real
Neon instance from .env, because the ticket's contract is that the seeded
universe (app/tools/seed_programme.py) is idempotent against — and readable
through the admin API from — the very database the API reads. The seed runs
inside the first test, so the module is self-sufficient; no schema is
created or dropped here.

NOTE on ordering: test_seed_is_idempotent... runs the seed; keep it first in
this file (or run `python -m app.tools.seed_programme` first) when selecting
individual tests on a fresh database.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import build_async_engine, get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    create_admin_token,
)
from app.main import app
from app.models import (
    AlertRecord,
    AttendanceRecord,
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    SessionRecord,
    TabletDevice,
)
from app.tools.seed_programme import SEED_TABLES, seed_programme

# conftest forces DATABASE_URL to sqlite for the app settings; the real Neon
# URL is read straight from .env so the OTHER tests keep their isolated DB
# (never point os.environ["DATABASE_URL"] at Neon here — conftest's
# session_maker fixture would then drop_all() the real database).


def _env_database_url() -> str | None:
    """Provisioned-database URL (Neon locally, none in CI checkout),
    normalised like Settings.async_database_url.

    conftest forces the env DATABASE_URL to sqlite before the app settings
    are cached, so get_settings() cannot be used here; the raw .env value
    is normalised inline. Returns None when no .env / DATABASE_URL exists
    so the integration suite skips cleanly in CI instead of erroring.
    """
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("DATABASE_URL"):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            if value:
                if value.startswith("postgresql://"):
                    return value.replace("postgresql://", "postgresql+asyncpg://", 1)
                if value.startswith("postgres://"):
                    return value.replace("postgres://", "postgresql+asyncpg://", 1)
                return value
    return None

TEST_ADMIN_EMAIL = "admin-programme-tests@wfp-snd.local"
TEST_READONLY_EMAIL = "readonly-programme-tests@wfp-snd.local"


# ------------------------------------------------------------------ fixtures


@pytest_asyncio.fixture
async def neon() -> async_sessionmaker[AsyncSession]:
    """Session maker bound to the provisioned database (no create/drop).

    Skips the whole integration suite when no .env DATABASE_URL exists —
    e.g. the CI checkout, which has a disposable Postgres for the isolated
    unit/contract tests but no Neon credentials."""
    url = _env_database_url()
    if url is None:
        pytest.skip("provisioned DATABASE_URL not available (local-only integration suite)")
    engine = build_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield maker
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def admin_client(neon: async_sessionmaker[AsyncSession]) -> AsyncClient:
    """App client whose DB session is the real Neon database."""

    async def override_get_session(request: Request):
        async with neon() as session:
            request.state.db = session
            yield session

    app.dependency_overrides[get_session] = override_get_session
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def admin_headers() -> dict[str, str]:
    # Tokens are minted directly: require_admin_role validates the JWT
    # signature + role claim and never touches the admin_users table, so the
    # tests never create real admin rows (no credentials in the live DB or
    # in git history). Login-path credential handling is covered by
    # tests/test_admin_auth.py against the isolated test DB.
    return {"authorization": f"Bearer {create_admin_token(TEST_ADMIN_EMAIL, ROLE_ADMIN)}"}


@pytest_asyncio.fixture
async def readonly_headers() -> dict[str, str]:
    return {
        "authorization": f"Bearer {create_admin_token(TEST_READONLY_EMAIL, ROLE_ME_READONLY)}"
    }


# ------------------------------------------------------------------- helpers


async def _row_counts(session: AsyncSession) -> dict[str, int]:
    return {
        "communities": await session.scalar(select(func.count()).select_from(Community)),
        "cohorts": await session.scalar(select(func.count()).select_from(Cohort)),
        "tablet_devices": await session.scalar(select(func.count()).select_from(TabletDevice)),
        "facilitators": await session.scalar(select(func.count()).select_from(Facilitator)),
        "facilitator_assignments": await session.scalar(
            select(func.count()).select_from(FacilitatorAssignment)
        ),
        "participants": await session.scalar(select(func.count()).select_from(Participant)),
        "session_records": await session.scalar(
            select(func.count()).select_from(SessionRecord)
        ),
        "attendance_records": await session.scalar(
            select(func.count()).select_from(AttendanceRecord)
        ),
        "alert_records": await session.scalar(select(func.count()).select_from(AlertRecord)),
    }


def _python_band(last_sync: datetime | None, now: datetime) -> str:
    """Independent re-implementation of the API band rule (floor of days)."""
    if last_sync is None:
        return "stale"
    days = (now - last_sync).total_seconds() // 86400
    if days <= 7:
        return "active"
    if days <= 28:
        return "expected"
    return "stale"


# --------------------------------------------------------------------- tests


async def test_seed_is_idempotent_and_universe_complete(
    neon: async_sessionmaker[AsyncSession],
) -> None:
    """Run the seed twice: the second run must change nothing (INSERT-only)."""
    async with neon() as session:
        await seed_programme(session)  # first run (no-op if already seeded)
        before = await _row_counts(session)
    async with neon() as session:
        await seed_programme(session)  # second run
        after = await _row_counts(session)

    assert after == before, "re-running the seed must not change row counts"
    assert set(after) == set(SEED_TABLES)
    assert after["communities"] == 5
    assert after["cohorts"] == 13
    assert after["tablet_devices"] == 20
    assert after["facilitators"] == 9
    assert after["facilitator_assignments"] == 13
    # The seed owns a FLOOR, not an exact universe: legitimate admin actions
    # (single creates, bulk imports) add participants to the live DB. The
    # register-provisioned MIL-01 field roster (PIN'd participants created
    # through the audited admin API) is exactly such drift.
    assert after["participants"] >= 200
    assert after["alert_records"] == 8


async def test_overview_aggregates_match_sql_counts(
    admin_client: AsyncClient, admin_headers: dict[str, str], neon: async_sessionmaker[AsyncSession]
) -> None:
    r = await admin_client.get("/api/v1/admin/overview", headers=admin_headers)
    assert r.status_code == 200, r.text
    ov = r.json()

    async with neon() as s:
        now = datetime.now(UTC)
        syncs = (await s.scalars(select(TabletDevice.last_sync_at_utc))).all()
        bands = Counter(_python_band(ls, now) for ls in syncs)
        synced_30d = sum(1 for ls in syncs if ls is not None and ls >= now - timedelta(days=30))
        p_total = await s.scalar(select(func.count()).select_from(Participant))
        p_active = await s.scalar(
            select(func.count()).select_from(Participant).where(Participant.active.is_(True))
        )
        p_optin = await s.scalar(
            select(func.count()).select_from(Participant).where(Participant.ivr_opt_in.is_(True))
        )
        c_total = await s.scalar(select(func.count()).select_from(Community))
        c_active = await s.scalar(
            select(func.count()).select_from(Community).where(Community.active.is_(True))
        )
        audiences = dict(
            (await s.execute(select(Cohort.audience, func.count()).group_by(Cohort.audience))).all()
        )

    # Devices: registry facts + bands recomputed independently from the DB.
    # synced_30d is recomputed, not hardcoded: the seed's sync timestamps are
    # frozen at a fixed anchor date, so a literal `17` would age out of the
    # 30-day window and fail around 2027-01-25 despite a correct API.
    assert ov["devices"]["total"] == len(syncs) == 20
    assert ov["devices"]["synced_30d"] == synced_30d
    assert ov["devices"]["by_band"] == {
        "active": bands.get("active", 0),
        "expected": bands.get("expected", 0),
        "stale": bands.get("stale", 0),
    }
    assert sum(ov["devices"]["by_band"].values()) == 20

    # Communities / cohorts.
    assert ov["communities"] == {"total": c_total, "active": c_active}
    assert ov["cohorts"]["by_audience"] == {"HUSBAND": 4, "MIL": 4, "PBW": 5} == {
        k: int(v) for k, v in audiences.items()
    }
    assert ov["cohorts"]["total"] == sum(audiences.values()) == 13

    # Participants: the seed guarantees the FLOORS (exactly 200 coded at
    # seed time; IVR opt-in minority per the seed rule); live admin drift
    # (single creates, bulk imports) only adds. The API-vs-SQL equality is
    # the real invariant and stays exact.
    assert ov["participants"]["total"] == p_total
    assert p_total >= 200
    assert ov["participants"]["active"] == p_active
    assert p_active >= 189
    assert ov["participants"]["ivr_opted_in"] == p_optin
    assert p_optin >= 61
    assert 0 < ov["participants"]["ivr_opted_in"] < ov["participants"]["total"]

    # Alerts: statuses mostly open (§13 mirror).
    assert ov["alerts"] == {"open": 6, "acknowledged": 2, "resolved": 0, "critical_open": 3}


async def test_communities_list_and_active_filter(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/communities", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 5
    by_code = {c["community_code"]: c for c in body}
    smb = by_code["COM-SMBC"]
    assert smb["display_name"] == "Maralal Central"
    assert smb["county"] == "Samburu" and smb["subcounty"] == "Samburu Central"
    assert smb["ward"] == "Maralal" and smb["active"] is True
    assert smb["cohort_count"] == 4  # MIL-01, HUSB-01, PBW-01, PBW-03
    assert smb["device_count"] == 7  # C-001, C-002, C-010 + H-001..H-004

    r = await admin_client.get(
        "/api/v1/admin/communities", params={"active": "true"}, headers=admin_headers
    )
    assert r.status_code == 200
    assert len(r.json()) == 5  # all seeded communities are active


async def test_community_detail_with_cohorts_assignments_devices(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/communities/COM-SMBC", headers=admin_headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["community"]["community_code"] == "COM-SMBC"
    cohorts = {c["group_code"]: c for c in body["cohorts"]}
    assert set(cohorts) == {
        "GRP-SMBC-PBW-01",
        "GRP-SMBC-MIL-01",
        "GRP-SMBC-HUSB-01",
        "GRP-SMBC-PBW-03",
    }
    # Assignment history via join: current FAC-001 + ended FAC-003 transfer.
    pbw03 = cohorts["GRP-SMBC-PBW-03"]
    assert pbw03["roster_size"] == 80 and pbw03["audience"] == "PBW"
    assignments = {a["facilitator_code"]: a for a in pbw03["assignments"]}
    assert assignments["FAC-001"]["is_current"] is True
    assert assignments["FAC-001"]["valid_from"] == "2026-10-12"
    assert assignments["FAC-003"]["is_current"] is False
    assert assignments["FAC-003"]["valid_to"] == "2026-10-12"
    assert cohorts["GRP-SMBC-PBW-01"]["active"] is False  # archived rotation

    devices = {d["tablet_device_id"]: d for d in body["devices"]}
    assert "TAB-SMB-C-001" in devices and "TAB-SMB-H-004" in devices
    assert devices["TAB-SMB-C-001"]["community_name"] == "Maralal Central"

    r = await admin_client.get("/api/v1/admin/communities/COM-XXXX", headers=admin_headers)
    assert r.status_code == 404


async def test_cohorts_list_with_facilitator_join(
    admin_client: AsyncClient, admin_headers: dict[str, str], neon: async_sessionmaker[AsyncSession]
) -> None:
    r = await admin_client.get("/api/v1/admin/cohorts", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 13
    by_code = {c["group_code"]: c for c in body}

    pbw03 = by_code["GRP-SMBC-PBW-03"]
    assert pbw03["community_name"] == "Maralal Central"
    assert pbw03["audience"] == "PBW"
    assert pbw03["roster_size"] == 80
    assert pbw03["facilitator_code"] == "FAC-001"

    # participant_count = ACTIVE roster rows, equal to an independent SQL
    # count (the honest group size — never the seeded roster_size fiction).
    async with neon() as s:
        for code in ("GRP-SMBC-PBW-03", "GRP-SMBC-MIL-01"):
            sql_active = await s.scalar(
                select(func.count())
                .select_from(Participant)
                .join(Cohort, Cohort.id == Participant.cohort_id)
                .where(Cohort.group_code == code, Participant.active.is_(True))
            )
            assert by_code[code]["participant_count"] == sql_active

    # Planned cohort: no facilitator yet, roster not set.
    planned = by_code["GRP-ARCP-HUSB-01"]
    assert planned["facilitator_code"] is None
    assert planned["roster_size"] == 0 and planned["active"] is False
    assert planned["participant_count"] == 0

    # Baragoi: FAC-007 currently leads both cohorts (multi-group rule).
    assert by_code["GRP-BARG-MIL-01"]["facilitator_code"] == "FAC-007"
    assert by_code["GRP-BARG-HUSB-01"]["facilitator_code"] == "FAC-007"


async def test_cohort_detail_read_model_pbw03(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """The group read model groups the whole delivery spine for a seeded
    roster cohort: facts, geography, assignment history, paged roster,
    and the devices that pull the roster manifest."""
    r = await admin_client.get(
        "/api/v1/admin/cohorts/GRP-SMBC-PBW-03", headers=admin_headers
    )
    assert r.status_code == 200
    body = r.json()

    assert body["cohort"]["group_code"] == "GRP-SMBC-PBW-03"
    assert body["cohort"]["audience"] == "PBW"
    assert body["community"] == {
        "community_code": "COM-SMBC",
        "display_name": "Maralal Central",
    }

    # Custodianship transfer preserved: FAC-001 current, FAC-003 history.
    assignments = body["cohort"]["assignments"]
    current = [a for a in assignments if a["is_current"]]
    assert [(a["facilitator_code"], a["cohort_code"]) for a in current] == [
        ("FAC-001", "GRP-SMBC-PBW-03")
    ]
    assert any(
        a["facilitator_code"] == "FAC-003" and not a["is_current"]
        for a in assignments
    )

    # The 80-person rotation roster, register order.
    assert body["participants_total"] == 80
    assert len(body["participants"]) == 80
    codes = [p["participant_code"] for p in body["participants"]]
    assert codes == sorted(codes)
    assert all(p["cohort_code"] == "GRP-SMBC-PBW-03" for p in body["participants"])

    # Devices pulling this roster: pinned household tablets + the current
    # facilitator's tablet (manifest scope).
    device_ids = {d["tablet_device_id"] for d in body["devices"]}
    assert {"TAB-SMB-H-001", "TAB-SMB-C-001"} <= device_ids

    # Roster paging.
    r = await admin_client.get(
        "/api/v1/admin/cohorts/GRP-SMBC-PBW-03",
        params={"roster_limit": 10, "roster_offset": 70},
        headers=admin_headers,
    )
    assert r.status_code == 200
    assert len(r.json()["participants"]) == 10


async def test_cohort_detail_roll_call_group_and_404(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get(
        "/api/v1/admin/cohorts/GRP-SMBC-MIL-01", headers=admin_headers
    )
    assert r.status_code == 200
    body = r.json()
    assert body["cohort"]["audience"] == "MIL"
    assert body["community"]["community_code"] == "COM-SMBC"
    assert any(
        a["facilitator_code"] == "FAC-001" and a["is_current"]
        for a in body["cohort"]["assignments"]
    )
    assert "TAB-SMB-C-001" in {d["tablet_device_id"] for d in body["devices"]}

    r = await admin_client.get(
        "/api/v1/admin/cohorts/GRP-NOPE-404", headers=admin_headers
    )
    assert r.status_code == 404


async def test_devices_list_bands(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/devices", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 20
    by_id = {d["tablet_device_id"]: d for d in body}

    # Never-connected household tablet: honest nulls + stale band.
    h010 = by_id["TAB-SMB-H-010"]
    assert h010["last_sync_at_utc"] is None
    assert h010["days_since_sync"] is None
    assert h010["sync_band"] == "stale"
    assert h010["apk_version"] is None and h010["active_package_version"] is None
    assert h010["last_queue_rows"] is None and h010["battery_pct"] is None

    # The 38-day-old hub spare is stale; every listed device has a band.
    assert by_id["TAB-SMB-C-010"]["sync_band"] == "stale"
    assert all(d["sync_band"] in ("active", "expected", "stale") for d in body)


async def test_device_detail_registry_facts(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/devices/TAB-SMB-C-010", headers=admin_headers)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["asset_tag"] == "WFP-SND-0010"
    assert d["device_profile"] == "FACILITATOR"
    assert d["community_code"] == "COM-SMBC"
    assert d["custodian_code"] is None  # hub spare, unassigned
    assert d["group_cohort_id"] is None
    assert d["apk_version"] == "v1.0.0"
    assert d["active_package_version"] == "v1.1.0"
    assert d["roster_version"] == "v2"
    assert d["sync_band"] == "stale"
    assert d["days_since_sync"] >= 38  # seeded 2026-11-20, grows with real time
    assert d["last_queue_rows"] == 128
    assert d["battery_pct"] == 23
    assert d["storage_free_gb"] == 3  # registry 2.6 GB rounded to the INTEGER column
    assert d["revoked"] is False

    r = await admin_client.get("/api/v1/admin/devices/TAB-SMB-C-999", headers=admin_headers)
    assert r.status_code == 404


async def test_participants_list_filters_and_pagination(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    # Default limit 50 of the 332 named participants.
    r = await admin_client.get("/api/v1/admin/participants", headers=admin_headers)
    assert r.status_code == 200
    assert len(r.json()) == 50
    assert r.json()[0]["participant_code"] == "GRP-ANGN-HUSB-01-P01"  # code ordering

    # Cohort filter: the 80-strong Maralal household rotation.
    r = await admin_client.get(
        "/api/v1/admin/participants",
        params={"cohort_code": "GRP-SMBC-PBW-03", "limit": 100},
        headers=admin_headers,
    )
    assert r.status_code == 200
    smb = r.json()
    assert len(smb) == 80
    assert all(p["cohort_code"] == "GRP-SMBC-PBW-03" for p in smb)

    # Archer's Post rotation is 30 strong.
    r = await admin_client.get(
        "/api/v1/admin/participants",
        params={"cohort_code": "GRP-ARCP-PBW-01", "limit": 100},
        headers=admin_headers,
    )
    assert len(r.json()) == 30

    # Inactive minority: hand-authored + every 17th bulk participant → 15
    # of 332 across the full named universe.
    r = await admin_client.get(
        "/api/v1/admin/participants",
        params={"active": "false", "limit": 200},
        headers=admin_headers,
    )
    assert r.status_code == 200
    assert len(r.json()) == 15

    # Offset walks the same ordering.
    r = await admin_client.get(
        "/api/v1/admin/participants", params={"limit": 5, "offset": 5}, headers=admin_headers
    )
    page2 = r.json()
    assert page2[0]["participant_code"] == "GRP-ANGN-HUSB-01-P06"


async def test_participant_detail_privacy(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get(
        "/api/v1/admin/participants/GRP-SMBC-PBW-03-P01", headers=admin_headers
    )
    assert r.status_code == 200, r.text
    body = r.json()

    # §04: participant payloads carry ONLY these fields — never msisdn_hash
    # or surrogate ids. display_name is the admin-side roster name (never
    # on the tablet manifest); it may be None when not recorded.
    participant = body["participant"]
    assert set(participant) == {
        "participant_code",
        "cohort_code",
        "display_name",
        "preferred_language",
        "active",
        "ivr_opt_in",
        "ivr_consent_at_utc",
        # OPTIONAL register PIN (walkthrough 04): the tablet register shows
        # it beside the code; unlike msisdn_hash it is NOT private and may
        # be None when not provisioned.
        "pin_display",
    }
    assert "msisdn_hash" not in r.text and "password_hash" not in r.text

    assert participant["participant_code"] == "GRP-SMBC-PBW-03-P01"
    assert participant["cohort_code"] == "GRP-SMBC-PBW-03"
    assert participant["preferred_language"] == "samburu"
    assert participant["active"] is True
    assert participant["ivr_opt_in"] is True
    assert datetime.fromisoformat(participant["ivr_consent_at_utc"]) == datetime(
        2026, 12, 22, 7, 0, tzinfo=UTC
    )
    assert body["cohort"]["group_code"] == "GRP-SMBC-PBW-03"
    assert body["cohort"]["audience"] == "PBW"
    assert body["community"]["community_code"] == "COM-SMBC"
    assert body["community"]["display_name"] == "Maralal Central"

    r = await admin_client.get(
        "/api/v1/admin/participants/GRP-SMBC-PBW-03-P999", headers=admin_headers
    )
    assert r.status_code == 404


async def test_facilitators_list(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/facilitators", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 9
    by_code = {f["facilitator_code"]: f for f in body}

    assert by_code["FAC-001"]["display_name"] == "Grace Naserian"
    assert by_code["FAC-001"]["languages"] == ["samburu", "sw"]
    assert by_code["FAC-001"]["community_name"] == "Maralal Central"
    assert sorted(by_code["FAC-001"]["cohort_codes"]) == [
        "GRP-SMBC-MIL-01",
        "GRP-SMBC-PBW-03",
    ]
    assert by_code["FAC-004"]["status"] == "on_leave"
    assert by_code["FAC-004"]["cohort_codes"] == []  # covered by FAC-009


async def test_facilitator_detail_history_and_device(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/facilitators/FAC-003", headers=admin_headers)
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["facilitator"]["facilitator_code"] == "FAC-003"
    assert body["facilitator"]["community_code"] == "COM-SGTM"
    assert body["facilitator"]["cohort_codes"] == ["GRP-SGTM-MIL-01"]

    # Full assignment history (§03: the ended transfer is preserved).
    history = {a["cohort_code"]: a for a in body["assignments"]}
    assert set(history) == {"GRP-SMBC-PBW-03", "GRP-SGTM-MIL-01"}
    assert history["GRP-SMBC-PBW-03"]["is_current"] is False
    assert history["GRP-SMBC-PBW-03"]["valid_from"] == "2026-10-05"
    assert history["GRP-SMBC-PBW-03"]["valid_to"] == "2026-10-12"
    assert history["GRP-SGTM-MIL-01"]["is_current"] is True
    assert history["GRP-SGTM-MIL-01"]["valid_from"] == "2026-10-12"

    # Their tablet, with the sync band computed.
    assert body["device"]["tablet_device_id"] == "TAB-SMB-C-003"
    assert body["device"]["community_name"] == "Suguta Marmar"
    assert body["device"]["sync_band"] in ("active", "expected", "stale")

    r = await admin_client.get("/api/v1/admin/facilitators/FAC-999", headers=admin_headers)
    assert r.status_code == 404


async def test_alerts_list_and_status_filter(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/alerts", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 8
    assert [a["alert_code"] for a in body] == [f"ALT-{i:03d}" for i in range(1, 9)]

    r = await admin_client.get(
        "/api/v1/admin/alerts", params={"status": "open"}, headers=admin_headers
    )
    assert r.status_code == 200
    open_alerts = r.json()
    assert len(open_alerts) == 6
    assert all(a["status"] == "open" for a in open_alerts)
    assert {a["severity"] for a in open_alerts} == {"warning", "critical"}

    r = await admin_client.get(
        "/api/v1/admin/alerts", params={"status": "resolved"}, headers=admin_headers
    )
    assert r.json() == []


async def test_alert_detail(
    admin_client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await admin_client.get("/api/v1/admin/alerts/ALT-002", headers=admin_headers)
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["severity"] == "critical"
    assert a["status"] == "open"
    assert a["alert_type"] == "Repeated sync failure"
    assert a["affected_kind"] == "device"
    assert a["affected_ref"] == "TAB-SMB-C-010"
    assert a["owner"] == "Admin lead"  # staff role, never a personal name
    assert a["occurrences"] == 1
    assert "E-SRV-UNAVAILABLE" in a["title"]
    assert a["recommended_action"]
    assert datetime.fromisoformat(a["first_occurred_at_utc"]) == datetime(
        2026, 11, 20, 15, 2, tzinfo=UTC
    )

    r = await admin_client.get("/api/v1/admin/alerts/ALT-999", headers=admin_headers)
    assert r.status_code == 404


async def test_admin_endpoints_require_a_valid_admin_token(
    admin_client: AsyncClient,
    admin_headers: dict[str, str],
    readonly_headers: dict[str, str],
) -> None:
    # No token → 401 on every admin programme route.
    for path in (
        "/api/v1/admin/overview",
        "/api/v1/admin/communities",
        "/api/v1/admin/cohorts",
        "/api/v1/admin/devices",
        "/api/v1/admin/participants",
        "/api/v1/admin/facilitators",
        "/api/v1/admin/alerts",
    ):
        r = await admin_client.get(path)
        assert r.status_code == 401, path

    # ME_READONLY may read (read-only API, both roles allowed).
    r = await admin_client.get("/api/v1/admin/overview", headers=readonly_headers)
    assert r.status_code == 200
    assert r.json()["devices"]["total"] == 20

    # ADMIN works.
    r = await admin_client.get("/api/v1/admin/overview", headers=admin_headers)
    assert r.status_code == 200
