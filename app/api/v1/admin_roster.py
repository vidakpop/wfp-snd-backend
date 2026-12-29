"""Admin roster writes — facilitator, community, cohort, assignment.

Contract (mirrors admin_actions.py):
- Writes require ROLE_ADMIN; ME_READONLY keeps read-only access.
- Codes are stable identifiers: uppercase letters/digits/hyphens,
  unique per entity (409 on duplicates — never auto-suffixed).
- Assignment history is preserved: assigning a new facilitator to a
  cohort closes the previous current assignment (valid_to = the new
  valid_from) instead of overwriting it (§03 replacement/transfer).
- Creation endpoints return the full record (201), so the portal can
  refresh without a second fetch.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import ROLE_ADMIN, Principal, require_admin_role
from app.models import (
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    TabletDevice,
)
from app.schemas.admin_programme import (
    AssignFacilitatorRequest,
    AssignmentOut,
    CohortOut,
    CommunityOut,
    CommunityPatchRequest,
    CreateCohortRequest,
    CreateCommunityRequest,
    CreateFacilitatorRequest,
    DeviceAssignmentRequest,
    DeviceOut,
    FacilitatorListItem,
)
from app.services.audit import COMMUNITY_CREATED, COMMUNITY_PATCHED, DEVICE_ASSIGNED, record

router = APIRouter(prefix="/admin", tags=["admin-roster"])

_admin_write = require_admin_role(ROLE_ADMIN)


def _conflict(entity: str, code: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"{entity} code {code!r} already exists — codes must be unique",
    )


def _missing(entity: str, code: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"{entity} {code!r} not found",
    )


async def _community_out(session: AsyncSession, c: Community) -> CommunityOut:
    return CommunityOut(
        community_code=c.community_code,
        display_name=c.display_name,
        county=c.county,
        subcounty=c.subcounty,
        ward=c.ward,
        default_language=c.default_language,
        active=c.active,
        notes=c.notes,
        created_at_utc=c.created_at_utc,
    )


async def _assignments_out(
    session: AsyncSession, cohort_id: str
) -> list[AssignmentOut]:
    rows = (
        await session.execute(
            select(FacilitatorAssignment, Facilitator)
            .join(
                Facilitator,
                FacilitatorAssignment.facilitator_id == Facilitator.id,
            )
            .where(FacilitatorAssignment.cohort_id == cohort_id)
            .order_by(FacilitatorAssignment.valid_from)
        )
    ).all()
    return [
        AssignmentOut(
            facilitator_code=f.facilitator_code,
            facilitator_name=f.display_name,
            cohort_code="",  # filled by the caller (single cohort context)
            valid_from=a.valid_from,
            valid_to=a.valid_to,
            is_current=a.is_current,
            note=a.note,
        )
        for a, f in rows
    ]


async def _cohort_out(session: AsyncSession, cohort: Cohort) -> CohortOut:
    assignments = await _assignments_out(session, cohort.id)
    for a in assignments:
        a.cohort_code = cohort.group_code
    return CohortOut(
        group_code=cohort.group_code,
        cohort_name=cohort.cohort_name,
        audience=cohort.audience,
        roster_size=cohort.roster_size,
        active=cohort.active,
        start_date=cohort.start_date,
        target_module=cohort.target_module,
        meeting_schedule=cohort.meeting_schedule,
        assignments=assignments,
    )


# ----------------------------------------------------------- facilitators --


@router.post(
    "/facilitators",
    response_model=FacilitatorListItem,
    status_code=status.HTTP_201_CREATED,
    summary="Create a facilitator (unique stable code)",
)
async def create_facilitator(
    body: CreateFacilitatorRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> FacilitatorListItem:
    existing = await session.scalar(
        select(Facilitator).where(
            Facilitator.facilitator_code == body.facilitator_code
        )
    )
    if existing is not None:
        raise _conflict("facilitator", body.facilitator_code)

    community_code: str | None = None
    community_name: str | None = None
    if body.device_id is not None:
        device = await session.get(TabletDevice, body.device_id)
        if device is None:
            raise _missing("device", body.device_id)
        if device.community_id:
            community = await session.get(Community, device.community_id)
            if community is not None:
                community_code = community.community_code
                community_name = community.display_name

    facilitator = Facilitator(
        facilitator_code=body.facilitator_code,
        display_name=body.display_name,
        email=body.email,
        languages=body.languages,
        status=body.status,
        device_id=body.device_id,
    )
    session.add(facilitator)
    await session.commit()
    await session.refresh(facilitator)
    return FacilitatorListItem(
        facilitator_code=facilitator.facilitator_code,
        display_name=facilitator.display_name,
        status=facilitator.status,
        languages=[
            lang.strip()
            for lang in facilitator.languages.split(",")
            if lang.strip()
        ],
        device_id=facilitator.device_id,
        community_code=community_code,
        community_name=community_name,
        cohort_codes=[],
    )


# ------------------------------------------------------------ communities --


@router.post(
    "/communities",
    response_model=CommunityOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a community (unique stable code)",
)
async def create_community(
    body: CreateCommunityRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> CommunityOut:
    existing = await session.scalar(
        select(Community).where(Community.community_code == body.community_code)
    )
    if existing is not None:
        raise _conflict("community", body.community_code)
    community = Community(
        community_code=body.community_code,
        display_name=body.display_name,
        county=body.county,
        subcounty=body.subcounty,
        ward=body.ward,
        default_language=body.default_language,
        notes=body.notes,
        active=body.active,
    )
    session.add(community)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=COMMUNITY_CREATED,
        target=community.community_code,
    )
    await session.commit()
    await session.refresh(community)
    return await _community_out(session, community)


# ----------------------------------------------------------------- cohorts --


@router.post(
    "/communities/{community_code}/cohorts",
    response_model=CohortOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a cohort inside a community (optional initial facilitator)",
)
async def create_cohort(
    community_code: str,
    body: CreateCohortRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> CohortOut:
    community = await session.scalar(
        select(Community).where(Community.community_code == community_code)
    )
    if community is None:
        raise _missing("community", community_code)
    dup = await session.scalar(
        select(Cohort).where(Cohort.group_code == body.group_code)
    )
    if dup is not None:
        raise _conflict("cohort", body.group_code)

    cohort = Cohort(
        group_code=body.group_code,
        community_id=community.id,
        audience=body.audience,
        cohort_name=body.cohort_name,
        start_date=body.start_date,
        target_module=body.target_module,
        meeting_schedule=body.meeting_schedule,
        roster_size=body.roster_size,
        active=body.active,
    )
    session.add(cohort)

    if body.facilitator_code is not None:
        facilitator = await session.scalar(
            select(Facilitator).where(
                Facilitator.facilitator_code == body.facilitator_code
            )
        )
        if facilitator is None:
            raise _missing("facilitator", body.facilitator_code)
        await session.flush()  # cohort.id before the assignment row
        session.add(
            FacilitatorAssignment(
                facilitator_id=facilitator.id,
                cohort_id=cohort.id,
                valid_from=body.valid_from or "1970-01-01",
                is_current=True,
            )
        )
    await session.commit()
    await session.refresh(cohort)
    return await _cohort_out(session, cohort)


@router.post(
    "/cohorts/{group_code}/facilitators",
    response_model=AssignmentOut,
    status_code=status.HTTP_201_CREATED,
    summary="Assign a facilitator to a cohort (replaces the current one, history kept)",
)
async def assign_facilitator(
    group_code: str,
    body: AssignFacilitatorRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> AssignmentOut:
    cohort = await session.scalar(
        select(Cohort).where(Cohort.group_code == group_code)
    )
    if cohort is None:
        raise _missing("cohort", group_code)
    facilitator = await session.scalar(
        select(Facilitator).where(
            Facilitator.facilitator_code == body.facilitator_code
        )
    )
    if facilitator is None:
        raise _missing("facilitator", body.facilitator_code)

    # Close the previous current assignment(s) — replacement history (§03).
    previous = (
        await session.scalars(
            select(FacilitatorAssignment).where(
                FacilitatorAssignment.cohort_id == cohort.id,
                FacilitatorAssignment.is_current.is_(True),
            )
        )
    ).all()
    for row in previous:
        row.is_current = False
        row.valid_to = row.valid_to or body.valid_from

    assignment = FacilitatorAssignment(
        facilitator_id=facilitator.id,
        cohort_id=cohort.id,
        valid_from=body.valid_from,
        valid_to=body.valid_to,
        is_current=True,
        note=body.note,
    )
    session.add(assignment)
    await session.commit()
    await session.refresh(assignment)
    return AssignmentOut(
        facilitator_code=facilitator.facilitator_code,
        facilitator_name=facilitator.display_name,
        cohort_code=cohort.group_code,
        valid_from=assignment.valid_from,
        valid_to=assignment.valid_to,
        is_current=assignment.is_current,
        note=assignment.note,
    )


# -------------------------------------------------- community edit/assign --


@router.patch(
    "/communities/{community_code}",
    response_model=CommunityOut,
    summary="Edit a community (partial; archive via active=false)",
)
async def patch_community(
    community_code: str,
    body: CommunityPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> CommunityOut:
    community = await session.scalar(
        select(Community).where(Community.community_code == community_code)
    )
    if community is None:
        raise _missing("community", community_code)
    changed = False
    changed_fields: list[str] = []
    for field in (
        "display_name",
        "county",
        "subcounty",
        "ward",
        "default_language",
        "notes",
        "active",
    ):
        value = getattr(body, field)
        if value is not None:
            setattr(community, field, value)
            changed = True
            changed_fields.append(field)
    if not changed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=COMMUNITY_PATCHED,
        target=community.community_code,
        detail={"fields": changed_fields},
    )
    await session.commit()
    await session.refresh(community)
    return await _community_out(session, community)


@router.post(
    "/devices/{device_id}/assignment",
    response_model=DeviceOut,
    summary="Assign a tablet to a community (optionally a cohort inside it)",
)
async def assign_device(
    device_id: str,
    body: DeviceAssignmentRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeviceOut:
    device = await session.get(TabletDevice, device_id)
    if device is None:
        raise _missing("device", device_id)
    community = await session.scalar(
        select(Community).where(Community.community_code == body.community_code)
    )
    if community is None:
        raise _missing("community", body.community_code)

    cohort = None
    if body.group_code is not None:
        cohort = await session.scalar(
            select(Cohort).where(Cohort.group_code == body.group_code)
        )
        if cohort is None:
            raise _missing("cohort", body.group_code)
        if cohort.community_id != community.id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"cohort {body.group_code!r} does not belong to "
                    f"community {body.community_code!r}"
                ),
            )

    device.community_id = community.id
    device.group_cohort_id = cohort.group_code if cohort else None
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=DEVICE_ASSIGNED,
        target=device.tablet_device_id,
        detail={
            "community_code": community.community_code,
            "group_code": cohort.group_code if cohort else None,
        },
    )
    await session.commit()
    await session.refresh(device)

    return DeviceOut(
        tablet_device_id=device.tablet_device_id,
        device_profile=device.device_profile,  # type: ignore[arg-type]
        asset_tag=device.asset_tag,
        community_code=community.community_code,
        community_name=community.display_name,
        custodian_code=device.custodian_code,
        group_cohort_id=device.group_cohort_id,
        apk_version=device.apk_version,
        active_package_version=device.active_package_version,
        roster_version=device.roster_version,
        last_sync_at_utc=device.last_sync_at_utc,
        last_seen_at_utc=device.last_seen_at_utc,
        days_since_sync=None,
        sync_band="active",  # type: ignore[arg-type]  # placeholder band on write
        last_queue_rows=device.last_queue_rows,
        battery_pct=device.battery_pct,
        storage_free_gb=device.storage_free_gb,
        provisioned_at_utc=device.provisioned_at_utc,
        revoked=device.revoked,
    )
