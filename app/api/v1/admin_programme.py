"""Admin programme read API (overview aggregates + registry entities).

Read-only console endpoints over the programme universe seeded into Neon
(app/tools/seed_programme.py, mirroring the frontend registry). Every route
accepts both admin roles (ADMIN, ME_READONLY) — there is no write path here.

Honesty rules (admin brief §03/§08/§13):
- Sync bands are computed from tablet_devices.last_sync_at_utc vs now()
  (active ≤ 7d · expected 8–28d · stale > 28d or never synced), floor-of-days
  exactly like the frontend's daysSinceSync. Counts are SQL aggregates over
  whatever is actually in the database — no fake numbers, empty → 0.
- Facilitator community is derived from the facilitator's tablet (the
  schema has no facilitator community column).
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    require_admin_role,
)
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
from app.schemas.admin_programme import (
    AlertOut,
    AlertStatus,
    AssignmentOut,
    AttendanceRowOut,
    CohortDetail,
    CohortListItem,
    CohortOut,
    CohortRef,
    CohortSessionStats,
    CommunityDetail,
    CommunityListItem,
    CommunityOut,
    CommunityRef,
    DeviceOut,
    FacilitatorDetail,
    FacilitatorListItem,
    ParticipantDetail,
    ParticipantOut,
    ProgrammeOverview,
    SessionDetail,
    SessionListItem,
)

router = APIRouter(prefix="/admin", tags=["admin-programme"])

# Read-only API: both admin roles may read everything.
_admin = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)

# Band cutoffs in continuous time. floor(age_days) ≤ 7  ⟺  age < 8d,
# floor(age_days) ≤ 28 ⟺ age < 29d — mirrors registry.ts daysSinceSync.
_ACTIVE_CUTOFF = timedelta(days=8)
_EXPECTED_CUTOFF = timedelta(days=29)
_SYNCED_30D_CUTOFF = timedelta(days=30)


# ---------------------------------------------------------------- helpers ----


def _days_since(last_sync: datetime | None, now: datetime) -> int | None:
    if last_sync is None:
        return None
    return int((now - last_sync).total_seconds() // 86400)


def _cohort_session_stats(
    sessions: Sequence[SessionRecord], active_roster: int
) -> CohortSessionStats:
    """Honest roll-up over the typed projection rows for one group.

    attendance_rate_pct is average attendance: total registered across
    sessions / (active roster size x sessions) — None when the group has
    no active roster — never a fake denominator over zero.
    """
    total = len(sessions)
    completed = sum(
        1 for s in sessions if s.completion_status == "COMPLETED"
    )
    dated = [s for s in sessions if s.session_date_local]
    last = max(dated, key=lambda s: s.session_date_local, default=None)
    registered = sum(s.attendees_registered_count or 0 for s in sessions)
    guests = sum(s.attendees_guest_count or 0 for s in sessions)
    rate: float | None = None
    if active_roster > 0 and total > 0:
        rate = round(100 * registered / (active_roster * total), 1)
    return CohortSessionStats(
        sessions_total=total,
        sessions_completed=completed,
        last_session_date_local=last.session_date_local if last else None,
        last_session_module_id=last.module_id if last else None,
        registered_total=registered,
        guests_total=guests,
        attendance_rate_pct=rate,
    )


def _sync_band(last_sync: datetime | None, now: datetime) -> str:
    days = _days_since(last_sync, now)
    if days is None or days > 28:
        return "stale"
    return "active" if days <= 7 else "expected"


def _device_out(
    device: TabletDevice,
    now: datetime,
    community_code: str | None = None,
    community_name: str | None = None,
) -> DeviceOut:
    return DeviceOut(
        tablet_device_id=device.tablet_device_id,
        device_profile=device.device_profile,
        asset_tag=device.asset_tag,
        community_code=community_code,
        community_name=community_name,
        custodian_code=device.custodian_code,
        group_cohort_id=device.group_cohort_id,
        apk_version=device.apk_version,
        active_package_version=device.active_package_version,
        roster_version=device.roster_version,
        last_sync_at_utc=device.last_sync_at_utc,
        last_seen_at_utc=device.last_seen_at_utc,
        days_since_sync=_days_since(device.last_sync_at_utc, now),
        sync_band=_sync_band(device.last_sync_at_utc, now),
        last_queue_rows=device.last_queue_rows,
        battery_pct=device.battery_pct,
        storage_free_gb=device.storage_free_gb,
        provisioned_at_utc=device.provisioned_at_utc,
        revoked=device.revoked,
    )


def _int(value: object) -> int:
    """SQL SUM() is NULL over zero rows — honest 0, never a fake number."""
    return int(value) if value is not None else 0


async def _get_community_or_404(
    session: AsyncSession, community_code: str
) -> Community:
    community = await session.scalar(
        select(Community).where(Community.community_code == community_code)
    )
    if community is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"community {community_code!r} not found",
        )
    return community


async def _assignments_for_cohorts(
    session: AsyncSession, cohort_ids: Sequence[str]
) -> dict[str, list[AssignmentOut]]:
    """Assignment history per cohort (facilitator + group codes via joins)."""
    if not cohort_ids:
        return {}
    rows = (
        await session.execute(
            select(FacilitatorAssignment, Facilitator, Cohort.group_code)
            .join(Facilitator, FacilitatorAssignment.facilitator_id == Facilitator.id)
            .join(Cohort, FacilitatorAssignment.cohort_id == Cohort.id)
            .where(FacilitatorAssignment.cohort_id.in_(cohort_ids))
            .order_by(Cohort.group_code, FacilitatorAssignment.valid_from)
        )
    ).all()
    by_cohort: dict[str, list[AssignmentOut]] = {}
    for assignment, facilitator, group_code in rows:
        by_cohort.setdefault(group_code, []).append(
            AssignmentOut(
                facilitator_code=facilitator.facilitator_code,
                facilitator_name=facilitator.display_name,
                cohort_code=group_code,
                valid_from=assignment.valid_from,
                valid_to=assignment.valid_to,
                is_current=assignment.is_current,
                note=assignment.note,
            )
        )
    return by_cohort


# ---------------------------------------------------------------- overview ----


@router.get(
    "/overview",
    response_model=ProgrammeOverview,
    summary="Programme-wide SQL aggregates (devices/communities/cohorts/participants/alerts)",
)
async def programme_overview(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> ProgrammeOverview:
    now = datetime.now(UTC)

    # Devices: one aggregate query; bands share the floor-of-days semantics
    # of _sync_band via their continuous cutoffs.
    devices_row = (
        await session.execute(
            select(
                func.count(),
                func.sum(
                    case(
                        (TabletDevice.last_sync_at_utc >= now - _SYNCED_30D_CUTOFF, 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (TabletDevice.last_sync_at_utc > now - _ACTIVE_CUTOFF, 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (
                            and_(
                                TabletDevice.last_sync_at_utc <= now - _ACTIVE_CUTOFF,
                                TabletDevice.last_sync_at_utc > now - _EXPECTED_CUTOFF,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (
                            or_(
                                TabletDevice.last_sync_at_utc <= now - _EXPECTED_CUTOFF,
                                TabletDevice.last_sync_at_utc.is_(None),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
            ).select_from(TabletDevice)
        )
    ).one()

    communities_row = (
        await session.execute(
            select(
                func.count(),
                func.sum(case((Community.active.is_(True), 1), else_=0)),
            ).select_from(Community)
        )
    ).one()

    cohorts_by_audience = {
        audience: int(count)
        for audience, count in (
            await session.execute(
                select(Cohort.audience, func.count())
                .group_by(Cohort.audience)
                .order_by(Cohort.audience)
            )
        ).all()
    }

    participants_row = (
        await session.execute(
            select(
                func.count(),
                func.sum(case((Participant.active.is_(True), 1), else_=0)),
                func.sum(case((Participant.ivr_opt_in.is_(True), 1), else_=0)),
            ).select_from(Participant)
        )
    ).one()

    alerts_row = (
        await session.execute(
            select(
                func.sum(case((AlertRecord.status == "open", 1), else_=0)),
                func.sum(case((AlertRecord.status == "acknowledged", 1), else_=0)),
                func.sum(case((AlertRecord.status == "resolved", 1), else_=0)),
                func.sum(
                    case(
                        (
                            and_(
                                AlertRecord.severity == "critical",
                                AlertRecord.status == "open",
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
            ).select_from(AlertRecord)
        )
    ).one()

    return ProgrammeOverview(
        devices={
            "total": _int(devices_row[0]),
            "synced_30d": _int(devices_row[1]),
            "by_band": {
                "active": _int(devices_row[2]),
                "expected": _int(devices_row[3]),
                "stale": _int(devices_row[4]),
            },
        },
        communities={
            "total": _int(communities_row[0]),
            "active": _int(communities_row[1]),
        },
        cohorts={
            "total": sum(cohorts_by_audience.values()),
            "by_audience": cohorts_by_audience,
        },
        participants={
            "total": _int(participants_row[0]),
            "active": _int(participants_row[1]),
            "ivr_opted_in": _int(participants_row[2]),
        },
        alerts={
            "open": _int(alerts_row[0]),
            "acknowledged": _int(alerts_row[1]),
            "resolved": _int(alerts_row[2]),
            "critical_open": _int(alerts_row[3]),
        },
    )


# -------------------------------------------------------------- communities ----


@router.get(
    "/communities",
    response_model=list[CommunityListItem],
    summary="List communities (optional ?active= filter)",
)
async def list_communities(
    active: bool | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[CommunityListItem]:
    cohort_counts = dict(
        (
            await session.execute(
                select(Cohort.community_id, func.count()).group_by(Cohort.community_id)
            )
        ).all()
    )
    device_counts = dict(
        (
            await session.execute(
                select(TabletDevice.community_id, func.count()).group_by(TabletDevice.community_id)
            )
        ).all()
    )
    stmt = select(Community).order_by(Community.community_code)
    if active is not None:
        stmt = stmt.where(Community.active == active)
    communities = (await session.scalars(stmt)).all()
    return [
        CommunityListItem(
            community_code=c.community_code,
            display_name=c.display_name,
            county=c.county,
            subcounty=c.subcounty,
            ward=c.ward,
            default_language=c.default_language,
            active=c.active,
            notes=c.notes,
            created_at_utc=c.created_at_utc,
            cohort_count=cohort_counts.get(c.id, 0),
            device_count=device_counts.get(c.id, 0),
        )
        for c in communities
    ]


@router.get(
    "/communities/{community_code}",
    response_model=CommunityDetail,
    summary="Community + its cohorts (with facilitator assignments) + its devices",
)
async def get_community(
    community_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> CommunityDetail:
    now = datetime.now(UTC)
    community = await _get_community_or_404(session, community_code)

    cohorts = (
        await session.scalars(
            select(Cohort)
            .where(Cohort.community_id == community.id)
            .order_by(Cohort.group_code)
        )
    ).all()
    assignments = await _assignments_for_cohorts(session, [c.id for c in cohorts])
    community_counts = dict(
        (
            await session.execute(
                select(Participant.cohort_id, func.count(Participant.id))
                .where(
                    Participant.active.is_(True),
                    Participant.cohort_id.in_([c.id for c in cohorts]),
                )
                .group_by(Participant.cohort_id)
            )
        ).all()
    )

    devices = (
        await session.scalars(
            select(TabletDevice)
            .where(TabletDevice.community_id == community.id)
            .order_by(TabletDevice.tablet_device_id)
        )
    ).all()

    return CommunityDetail(
        community=CommunityOut(
            community_code=community.community_code,
            display_name=community.display_name,
            county=community.county,
            subcounty=community.subcounty,
            ward=community.ward,
            default_language=community.default_language,
            active=community.active,
            notes=community.notes,
            created_at_utc=community.created_at_utc,
        ),
        cohorts=[
            CohortOut(
                group_code=c.group_code,
                cohort_name=c.cohort_name,
                audience=c.audience,
                roster_size=c.roster_size,
                participant_count=community_counts.get(c.id, 0),
                active=c.active,
                start_date=c.start_date,
                target_module=c.target_module,
                meeting_schedule=c.meeting_schedule,
                assignments=assignments.get(c.group_code, []),
            )
            for c in cohorts
        ],
        devices=[
            _device_out(d, now, community.community_code, community.display_name)
            for d in devices
        ],
    )


# ------------------------------------------------------------------ cohorts ----


@router.get(
    "/cohorts",
    response_model=list[CohortListItem],
    summary="Cohorts with community + current facilitator (join)",
)
async def list_cohorts(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[CohortListItem]:
    rows = (
        await session.execute(
            select(Cohort, Community, Facilitator)
            .outerjoin(Community, Cohort.community_id == Community.id)
            .outerjoin(
                FacilitatorAssignment,
                and_(
                    FacilitatorAssignment.cohort_id == Cohort.id,
                    FacilitatorAssignment.is_current.is_(True),
                ),
            )
            .outerjoin(
                Facilitator, FacilitatorAssignment.facilitator_id == Facilitator.id
            )
            .order_by(Cohort.group_code)
        )
    ).all()
    counts = dict(
        (
            await session.execute(
                select(
                    Participant.cohort_id,
                    func.count(Participant.id),
                )
                .where(Participant.active.is_(True))
                .group_by(Participant.cohort_id)
            )
        ).all()
    )
    cohort_ids = {cohort.id for cohort, _, _ in rows}
    active_counts = {
        cohort_id: counts.get(cohort_id, 0) for cohort_id in cohort_ids
    }
    return [
        CohortListItem(
            group_code=cohort.group_code,
            cohort_name=cohort.cohort_name,
            audience=cohort.audience,
            community_code=community.community_code if community else None,
            community_name=community.display_name if community else None,
            roster_size=cohort.roster_size,
            participant_count=active_counts[cohort.id],
            active=cohort.active,
            start_date=cohort.start_date,
            target_module=cohort.target_module,
            meeting_schedule=cohort.meeting_schedule,
            facilitator_code=facilitator.facilitator_code if facilitator else None,
            facilitator_name=facilitator.display_name if facilitator else None,
        )
        for cohort, community, facilitator in rows
    ]


@router.get(
    "/cohorts/{group_code}",
    response_model=CohortDetail,
    summary="Group read model: facts + assignment history + paged roster + pulling devices",
)
async def get_cohort(
    group_code: str,
    roster_limit: int = Query(default=200, ge=1, le=500),
    roster_offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> CohortDetail:
    row = (
        await session.execute(
            select(Cohort, Community)
            .outerjoin(Community, Cohort.community_id == Community.id)
            .where(Cohort.group_code == group_code)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"cohort {group_code!r} not found",
        )
    cohort, community = row
    now = datetime.now(UTC)

    # Assignment history for this cohort (facilitator + group codes via joins).
    assignments = (await _assignments_for_cohorts(session, [cohort.id])).get(
        cohort.group_code, []
    )

    # Paged roster in register order (by participant code).
    participant_rows = (
        await session.scalars(
            select(Participant)
            .where(Participant.cohort_id == cohort.id)
            .order_by(Participant.participant_code)
            .limit(roster_limit)
            .offset(roster_offset)
        )
    ).all()
    participants_total = (
        await session.scalar(
            select(func.count())
            .select_from(Participant)
            .where(Participant.cohort_id == cohort.id)
        )
        or 0
    )
    participants_active = (
        await session.scalar(
            select(func.count())
            .select_from(Participant)
            .where(
                Participant.cohort_id == cohort.id,
                Participant.active.is_(True),
            )
        )
        or 0
    )

    # Devices that pull this roster: pinned to the group, or hosting a
    # currently-assigned facilitator (the manifest scope, roster.py).
    assigned_device_ids = (
        await session.scalars(
            select(Facilitator.device_id)
            .join(
                FacilitatorAssignment,
                FacilitatorAssignment.facilitator_id == Facilitator.id,
            )
            .where(
                FacilitatorAssignment.cohort_id == cohort.id,
                FacilitatorAssignment.is_current.is_(True),
                Facilitator.device_id.is_not(None),
            )
        )
    ).all()
    device_rows = (
        await session.scalars(
            select(TabletDevice)
            .where(
                or_(
                    TabletDevice.group_cohort_id == cohort.group_code,
                    TabletDevice.tablet_device_id.in_(assigned_device_ids),
                )
            )
            .order_by(TabletDevice.tablet_device_id)
        )
    ).all()

    community_code = community.community_code if community else None
    community_name = community.display_name if community else None

    # Session roll-up from the typed delivery projection.
    cohort_sessions = (
        await session.scalars(
            select(SessionRecord).where(
                SessionRecord.group_cohort_id == cohort.group_code
            )
        )
    ).all()

    return CohortDetail(
        cohort=CohortOut(
            group_code=cohort.group_code,
            cohort_name=cohort.cohort_name,
            audience=cohort.audience,
            roster_size=cohort.roster_size,
            participant_count=participants_active,
            active=cohort.active,
            start_date=cohort.start_date,
            target_module=cohort.target_module,
            meeting_schedule=cohort.meeting_schedule,
            assignments=assignments,
        ),
        community=(
            CommunityRef(
                community_code=community_code, display_name=community_name
            )
            if community
            else None
        ),
        participants=[
            ParticipantOut(
                participant_code=p.participant_code,
                cohort_code=cohort.group_code,
                display_name=p.display_name,
                preferred_language=p.preferred_language,
                active=p.active,
                ivr_opt_in=p.ivr_opt_in,
                ivr_consent_at_utc=p.ivr_consent_at_utc,
                pin_display=p.pin_display,
            )
            for p in participant_rows
        ],
        participants_total=participants_total,
        devices=[
            _device_out(
                d,
                now,
                community_code=community_code,
                community_name=community_name,
            )
            for d in device_rows
        ],
        sessions=_cohort_session_stats(cohort_sessions, participants_active),
    )


# ------------------------------------------------------------------ devices ----


@router.get(
    "/devices",
    response_model=list[DeviceOut],
    summary="Fleet inventory with the sync band computed per device",
)
async def list_devices(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[DeviceOut]:
    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(TabletDevice, Community.community_code, Community.display_name)
            .outerjoin(Community, TabletDevice.community_id == Community.id)
            .order_by(TabletDevice.tablet_device_id)
        )
    ).all()
    return [
        _device_out(device, now, code, name) for device, code, name in rows
    ]


@router.get(
    "/devices/{tablet_device_id}",
    response_model=DeviceOut,
    summary="One device incl. registry facts (asset tag, custodian, versions, telemetry)",
)
async def get_device(
    tablet_device_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> DeviceOut:
    now = datetime.now(UTC)
    row = (
        await session.execute(
            select(TabletDevice, Community.community_code, Community.display_name)
            .outerjoin(Community, TabletDevice.community_id == Community.id)
            .where(TabletDevice.tablet_device_id == tablet_device_id)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"device {tablet_device_id!r} not found",
        )
    device, code, name = row
    return _device_out(device, now, code, name)


# -------------------------------------------------------------- sessions ----


@router.get(
    "/sessions",
    response_model=list[SessionListItem],
    summary=(
        "Synced sessions from the typed projections "
        "(?group_code= &facilitator_code= &tablet_device_id= &completion_status= "
        "&date_from= &date_to= &limit= &offset=, newest first)"
    ),
)
async def list_sessions(
    group_code: str | None = None,
    facilitator_code: str | None = None,
    tablet_device_id: str | None = None,
    completion_status: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[SessionListItem]:
    """Delivery history across the fleet, newest first.

    `date_from`/`date_to` filter on session_date_local (YYYY-MM-DD,
    inclusive, lexicographic on the ISO date string). `present_count` is
    the register roll-call truth: attendance projection rows marked
    present for that session.
    """
    present_counts = (
        select(
            AttendanceRecord.session_uuid,
            func.count().label("present_count"),
        )
        .where(AttendanceRecord.present.is_(True))
        .group_by(AttendanceRecord.session_uuid)
    ).subquery()

    stmt = select(SessionRecord, func.coalesce(present_counts.c.present_count, 0))
    stmt = stmt.outerjoin(
        present_counts, present_counts.c.session_uuid == SessionRecord.session_uuid
    )
    if group_code is not None:
        stmt = stmt.where(SessionRecord.group_cohort_id == group_code)
    if facilitator_code is not None:
        stmt = stmt.where(SessionRecord.facilitator_code == facilitator_code)
    if tablet_device_id is not None:
        stmt = stmt.where(SessionRecord.tablet_device_id == tablet_device_id)
    if completion_status is not None:
        stmt = stmt.where(SessionRecord.completion_status == completion_status)
    if date_from is not None:
        stmt = stmt.where(SessionRecord.session_date_local >= date_from)
    if date_to is not None:
        stmt = stmt.where(SessionRecord.session_date_local <= date_to)
    stmt = (
        stmt.order_by(
            SessionRecord.session_date_local.desc(),
            SessionRecord.started_at_local.desc(),
            SessionRecord.session_uuid,
        )
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(stmt)).all()

    def _item(record: SessionRecord, present: int) -> SessionListItem:
        return SessionListItem(
            session_uuid=record.session_uuid,
            tablet_device_id=record.tablet_device_id,
            device_profile=record.device_profile,
            delivery_mode=record.delivery_mode,
            audience_track=record.audience_track,
            module_id=record.module_id,
            facilitator_code=record.facilitator_code,
            group_cohort_id=record.group_cohort_id,
            session_date_local=record.session_date_local,
            started_at_local=record.started_at_local,
            ended_at_local=record.ended_at_local,
            completion_status=record.completion_status,
            attendees_registered_count=record.attendees_registered_count,
            attendees_guest_count=record.attendees_guest_count,
            active_duration_sec=record.active_duration_sec,
            quiz_score_pct=record.quiz_score_pct,
            present_count=present,
        )

    return [_item(record, int(present)) for record, present in rows]


@router.get(
    "/sessions/{session_uuid}",
    response_model=SessionDetail,
    summary="One synced session with its register roll-call rows",
)
async def get_session_record(
    session_uuid: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> SessionDetail:
    record = await session.get(SessionRecord, session_uuid)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"session {session_uuid!r} not found",
        )
    present = (
        await session.scalar(
            select(func.count())
            .select_from(AttendanceRecord)
            .where(
                AttendanceRecord.session_uuid == session_uuid,
                AttendanceRecord.present.is_(True),
            )
        )
        or 0
    )
    attendance_rows = (
        await session.scalars(
            select(AttendanceRecord)
            .where(AttendanceRecord.session_uuid == session_uuid)
            .order_by(AttendanceRecord.participant_code)
        )
    ).all()
    attendance = [
        AttendanceRowOut(
            attendance_uuid=a.attendance_uuid,
            session_uuid=a.session_uuid,
            group_cohort_id=a.group_cohort_id,
            participant_code=a.participant_code,
            display_label=a.display_label,
            present=a.present,
            pin_display=a.pin_display,
            ivr_linked=a.ivr_linked,
            ivr_mobile_masked=a.ivr_mobile_masked,
            ivr_link_consent=a.ivr_link_consent,
            recorded_at_local=a.recorded_at_local,
        )
        for a in attendance_rows
    ]
    return SessionDetail(
        session=SessionListItem(
            session_uuid=record.session_uuid,
            tablet_device_id=record.tablet_device_id,
            device_profile=record.device_profile,
            delivery_mode=record.delivery_mode,
            audience_track=record.audience_track,
            module_id=record.module_id,
            facilitator_code=record.facilitator_code,
            group_cohort_id=record.group_cohort_id,
            session_date_local=record.session_date_local,
            started_at_local=record.started_at_local,
            ended_at_local=record.ended_at_local,
            completion_status=record.completion_status,
            attendees_registered_count=record.attendees_registered_count,
            attendees_guest_count=record.attendees_guest_count,
            active_duration_sec=record.active_duration_sec,
            quiz_score_pct=record.quiz_score_pct,
            present_count=present,
        ),
        attendance=attendance,
    )


# ------------------------------------------------------------- participants ----


@router.get(
    "/participants",
    response_model=list[ParticipantOut],
    summary="Coded participants (?cohort_code= &active= &limit= &offset=, default limit 50)",
)
async def list_participants(
    cohort_code: str | None = None,
    active: bool | None = None,
    q: str | None = Query(
        default=None,
        max_length=120,
        description="Case-insensitive search over the participant code AND the roster name",
    ),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[ParticipantOut]:
    stmt = select(Participant, Cohort.group_code).join(
        Cohort, Participant.cohort_id == Cohort.id
    )
    if cohort_code is not None:
        stmt = stmt.where(Cohort.group_code == cohort_code)
    if active is not None:
        stmt = stmt.where(Participant.active == active)
    if q:
        needle = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Participant.participant_code.ilike(needle),
                Participant.display_name.ilike(needle),
            )
        )
    stmt = (
        stmt.order_by(Participant.participant_code).limit(limit).offset(offset)
    )
    rows = (await session.execute(stmt)).all()
    return [
        ParticipantOut(
            participant_code=p.participant_code,
            cohort_code=group_code,
            display_name=p.display_name,
            preferred_language=p.preferred_language,
            active=p.active,
            ivr_opt_in=p.ivr_opt_in,
            ivr_consent_at_utc=p.ivr_consent_at_utc,
            pin_display=p.pin_display,
        )
        for p, group_code in rows
    ]


@router.get(
    "/participants/{participant_code}",
    response_model=ParticipantDetail,
    summary="Participant + cohort + community (codes only, never msisdn)",
)
async def get_participant(
    participant_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> ParticipantDetail:
    row = (
        await session.execute(
            select(Participant, Cohort, Community)
            .join(Cohort, Participant.cohort_id == Cohort.id)
            .outerjoin(Community, Cohort.community_id == Community.id)
            .where(Participant.participant_code == participant_code)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"participant {participant_code!r} not found",
        )
    participant, cohort, community = row
    return ParticipantDetail(
        participant=ParticipantOut(
            participant_code=participant.participant_code,
            cohort_code=cohort.group_code,
            display_name=participant.display_name,
            preferred_language=participant.preferred_language,
            active=participant.active,
            ivr_opt_in=participant.ivr_opt_in,
            ivr_consent_at_utc=participant.ivr_consent_at_utc,
            pin_display=participant.pin_display,
        ),
        cohort=CohortRef(
            group_code=cohort.group_code,
            cohort_name=cohort.cohort_name,
            audience=cohort.audience,
        ),
        community=(
            CommunityRef(
                community_code=community.community_code,
                display_name=community.display_name,
            )
            if community
            else None
        ),
    )


# ------------------------------------------------------------- facilitators ----


@router.get(
    "/facilitators",
    response_model=list[FacilitatorListItem],
    summary="Facilitator roster with current cohort codes",
)
async def list_facilitators(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[FacilitatorListItem]:
    current_cohorts: dict[str, list[str]] = {}
    for facilitator_id, group_code in (
        await session.execute(
            select(Facilitator.id, Cohort.group_code)
            .join(
                FacilitatorAssignment,
                and_(
                    FacilitatorAssignment.facilitator_id == Facilitator.id,
                    FacilitatorAssignment.is_current.is_(True),
                ),
            )
            .join(Cohort, FacilitatorAssignment.cohort_id == Cohort.id)
            .order_by(Cohort.group_code)
        )
    ).all():
        current_cohorts.setdefault(facilitator_id, []).append(group_code)

    rows = (
        await session.execute(
            select(Facilitator, Community)
            .outerjoin(TabletDevice, Facilitator.device_id == TabletDevice.tablet_device_id)
            .outerjoin(Community, TabletDevice.community_id == Community.id)
            .order_by(Facilitator.facilitator_code)
        )
    ).all()
    return [
        FacilitatorListItem(
            facilitator_code=f.facilitator_code,
            display_name=f.display_name,
            status=f.status,
            languages=[lang.strip() for lang in f.languages.split(",") if lang.strip()],
            device_id=f.device_id,
            login_code=f.login_code,
            community_code=community.community_code if community else None,
            community_name=community.display_name if community else None,
            cohort_codes=current_cohorts.get(f.id, []),
        )
        for f, community in rows
    ]


@router.get(
    "/facilitators/{facilitator_code}",
    response_model=FacilitatorDetail,
    summary="Facilitator + full assignment history + their tablet",
)
async def get_facilitator(
    facilitator_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> FacilitatorDetail:
    now = datetime.now(UTC)
    row = (
        await session.execute(
            select(Facilitator, Community)
            .outerjoin(TabletDevice, Facilitator.device_id == TabletDevice.tablet_device_id)
            .outerjoin(Community, TabletDevice.community_id == Community.id)
            .where(Facilitator.facilitator_code == facilitator_code)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"facilitator {facilitator_code!r} not found",
        )
    facilitator, community = row

    # Assignment history (§03: ended transfers stay visible).
    assignments: list[AssignmentOut] = [
        AssignmentOut(
            facilitator_code=facilitator.facilitator_code,
            facilitator_name=facilitator.display_name,
            cohort_code=group_code,
            valid_from=assignment.valid_from,
            valid_to=assignment.valid_to,
            is_current=assignment.is_current,
            note=assignment.note,
        )
        for assignment, group_code in (
            await session.execute(
                select(FacilitatorAssignment, Cohort.group_code)
                .join(Cohort, FacilitatorAssignment.cohort_id == Cohort.id)
                .where(FacilitatorAssignment.facilitator_id == facilitator.id)
                .order_by(FacilitatorAssignment.valid_from)
            )
        ).all()
    ]
    current_codes = sorted(
        a.cohort_code for a in assignments if a.is_current
    )

    device = (
        await session.get(TabletDevice, facilitator.device_id)
        if facilitator.device_id
        else None
    )

    return FacilitatorDetail(
        facilitator=FacilitatorListItem(
            facilitator_code=facilitator.facilitator_code,
            display_name=facilitator.display_name,
            status=facilitator.status,
            languages=[
                lang.strip() for lang in facilitator.languages.split(",") if lang.strip()
            ],
            device_id=facilitator.device_id,
            login_code=facilitator.login_code,
            community_code=community.community_code if community else None,
            community_name=community.display_name if community else None,
            cohort_codes=current_codes,
        ),
        assignments=assignments,
        device=(
            _device_out(
                device,
                now,
                community.community_code if community else None,
                community.display_name if community else None,
            )
            if device
            else None
        ),
    )


# ------------------------------------------------------------------ alerts ----


@router.get(
    "/alerts",
    response_model=list[AlertOut],
    summary="Operational alerts (optional ?status= filter)",
)
async def list_alerts(
    alert_status: AlertStatus | None = Query(default=None, alias="status"),
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> list[AlertOut]:
    stmt = select(AlertRecord).order_by(AlertRecord.alert_code)
    if alert_status is not None:
        stmt = stmt.where(AlertRecord.status == alert_status)
    alerts = (await session.scalars(stmt)).all()
    return [_alert_out(a) for a in alerts]


def _alert_out(a: AlertRecord) -> AlertOut:
    return AlertOut(
        alert_code=a.alert_code,
        severity=a.severity,  # type: ignore[arg-type]  # DB values are seeded literals
        alert_type=a.alert_type,
        title=a.title,
        affected_kind=a.affected_kind,
        affected_ref=a.affected_ref,
        recommended_action=a.recommended_action,
        status=a.status,  # type: ignore[arg-type]
        owner=a.owner,
        occurrences=a.occurrences,
        first_occurred_at_utc=a.first_occurred_at_utc,
        latest_occurred_at_utc=a.latest_occurred_at_utc,
        resolution_note=a.resolution_note,
    )


@router.get(
    "/alerts/{alert_code}",
    response_model=AlertOut,
    summary="One alert incl. recommended action and resolution note",
)
async def get_alert(
    alert_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin,
) -> AlertOut:
    alert = await session.scalar(
        select(AlertRecord).where(AlertRecord.alert_code == alert_code)
    )
    if alert is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"alert {alert_code!r} not found",
        )
    return _alert_out(alert)
