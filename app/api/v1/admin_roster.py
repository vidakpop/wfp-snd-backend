"""Admin roster writes — facilitator, community, cohort, participant.

Contract (mirrors admin_actions.py):
- Writes require ROLE_ADMIN; ME_READONLY keeps read-only access.
- Codes are stable identifiers: uppercase letters/digits/hyphens,
  unique per entity (409 on duplicates — never auto-suffixed).
- Assignment history is preserved: assigning a new facilitator to a
  cohort closes the previous current assignment (valid_to = the new
  valid_from) instead of overwriting it (§03 replacement/transfer).
- Creation endpoints return the full record (201), so the portal can
  refresh without a second fetch.

Deletes — interlink integrity is the hard rule:
- NEVER a silent cascade. Every delete runs real count/link queries
  first; anything still referencing the row blocks the delete with an
  honest 422 naming the blockers (entity + count + codes). The client
  is told exactly what to resolve, never left with a mystery 500.
- Guards are queries, not trust: counts come from the database in the
  same transaction as the delete, so a blocked row cannot disappear.
  A defensive IntegrityError catch (race on Postgres) answers 422 too.
- Hard deletes, no soft-delete columns exist; the append-only audit log
  (COMMUNITY_DELETED / COHORT_DELETED / FACILITATOR_DELETED /
  PARTICIPANT_DELETED with the code in target and counts in detail) is
  the permanent ledger of what was removed.
- Participants are pseudonymous roster rows: no FK points at them
  (verified in the models — synced_entities references are payload JSON
  only), so a participant delete removes just that row.
"""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import ROLE_ADMIN, Principal, require_admin_role
from app.models import (
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    TabletDevice,
)
from app.schemas.admin_programme import (
    AssignFacilitatorRequest,
    AssignmentOut,
    CohortOut,
    CohortPatchRequest,
    CommunityOut,
    CommunityPatchRequest,
    CreateCohortRequest,
    CreateCommunityRequest,
    CreateFacilitatorRequest,
    CreateParticipantRequest,
    DeleteResult,
    DeviceAssignmentRequest,
    DeviceOut,
    FacilitatorListItem,
    FacilitatorPatchRequest,
    ParticipantConsentPatchRequest,
    ParticipantOut,
    ParticipantPatchRequest,
    ParticipantPinPatchRequest,
)
from app.services.audit import (
    COHORT_DELETED,
    COHORT_UPDATED,
    COMMUNITY_CREATED,
    COMMUNITY_DELETED,
    COMMUNITY_PATCHED,
    DEVICE_ASSIGNED,
    FACILITATOR_DELETED,
    FACILITATOR_UPDATED,
    PARTICIPANT_CREATED,
    PARTICIPANT_DELETED,
    PARTICIPANT_IVR_CONSENT,
    PARTICIPANT_UPDATED,
    record,
)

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


def _blocked(kind: str, code: str, blockers: list[str]) -> HTTPException:
    """422 naming what stops the delete — never a silent cascade."""
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=(
            f"{kind} {code!r} cannot be deleted while "
            f"{' and '.join(blockers)} still reference it — "
            "delete or reassign those first (nothing was cascaded)"
        ),
    )


async def _guarded_delete(
    session: AsyncSession, obj: object, kind: str, code: str
) -> None:
    """Hard delete + commit; a reference that appears between the guard
    queries and the commit (Postgres race) surfaces as an honest 422,
    never a raw 500. The audit row queued on the same session rolls back
    with the failed delete — it never describes a change that did not
    happen."""
    await session.delete(obj)
    try:
        await session.commit()
    except IntegrityError as exc:  # pragma: no cover — defensive
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"{kind} {code!r} is still referenced by a row that appeared "
                "during this request — refresh and retry"
            ),
        ) from exc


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
    participant_count = (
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
    return CohortOut(
        group_code=cohort.group_code,
        cohort_name=cohort.cohort_name,
        audience=cohort.audience,
        roster_size=cohort.roster_size,
        participant_count=participant_count,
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
        login_code=body.login_code,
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
        login_code=facilitator.login_code,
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


@router.patch(
    "/cohorts/{group_code}",
    response_model=CohortOut,
    summary="Edit cohort metadata (partial; group_code/audience/community are fixed)",
)
async def patch_cohort(
    group_code: str,
    body: CohortPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> CohortOut:
    cohort = await session.scalar(
        select(Cohort).where(Cohort.group_code == group_code)
    )
    if cohort is None:
        raise _missing("cohort", group_code)
    changed_fields: list[str] = []
    for field in (
        "cohort_name",
        "start_date",
        "target_module",
        "meeting_schedule",
        "roster_size",
        "active",
    ):
        value = getattr(body, field)
        if value is not None:
            setattr(cohort, field, value)
            changed_fields.append(field)
    if not changed_fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=COHORT_UPDATED,
        target=cohort.group_code,
        detail={"fields": changed_fields},
    )
    await session.commit()
    await session.refresh(cohort)
    return await _cohort_out(session, cohort)


@router.patch(
    "/facilitators/{facilitator_code}",
    response_model=FacilitatorListItem,
    summary="Edit facilitator metadata (partial; code and device link are fixed)",
)
async def patch_facilitator(
    facilitator_code: str,
    body: FacilitatorPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> FacilitatorListItem:
    facilitator = await session.scalar(
        select(Facilitator).where(Facilitator.facilitator_code == facilitator_code)
    )
    if facilitator is None:
        raise _missing("facilitator", facilitator_code)

    changed_fields: list[str] = []
    for field in ("display_name", "email", "languages", "status", "staff_reference", "login_code"):
        value = getattr(body, field)
        if value is not None:
            setattr(facilitator, field, value)
            changed_fields.append(field)
    if not changed_fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=FACILITATOR_UPDATED,
        target=facilitator.facilitator_code,
        detail={"fields": changed_fields},
    )
    await session.commit()
    await session.refresh(facilitator)

    # Roster item with the honest outer joins: a facilitator without a
    # device (or a device without a community) still answers with nulls.
    device = (
        await session.get(TabletDevice, facilitator.device_id)
        if facilitator.device_id
        else None
    )
    community = (
        await session.get(Community, device.community_id)
        if device is not None and device.community_id
        else None
    )
    current_cohorts = (
        await session.scalars(
            select(Cohort.group_code)
            .join(
                FacilitatorAssignment,
                and_(
                    FacilitatorAssignment.facilitator_id == facilitator.id,
                    FacilitatorAssignment.is_current.is_(True),
                ),
            )
            .where(FacilitatorAssignment.cohort_id == Cohort.id)
            .order_by(Cohort.group_code)
        )
    ).all()
    return FacilitatorListItem(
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
        cohort_codes=sorted(current_cohorts),
    )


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


# -------------------------------------------------------------- participants --


@router.post(
    "/participants",
    response_model=ParticipantOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create one coded participant (the bulk import's row logic, single row)",
)
async def create_participant(
    body: CreateParticipantRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ParticipantOut:
    existing = await session.scalar(
        select(Participant).where(
            Participant.participant_code == body.participant_code
        )
    )
    if existing is not None:
        raise _conflict("participant", body.participant_code)

    # The cohort determines the audience — no audience field to contradict.
    cohort = await session.scalar(
        select(Cohort).where(Cohort.group_code == body.group_code)
    )
    if cohort is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"group {body.group_code!r} not found",
        )

    participant = Participant(
        participant_code=body.participant_code,
        cohort_id=cohort.id,
        display_name=body.display_name,
        preferred_language=body.preferred_language,
        active=body.status == "active",
        pin_display=body.pin,
        # Consent is recorded separately, never assumed on create (§04).
        ivr_opt_in=False,
    )
    session.add(participant)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=PARTICIPANT_CREATED,
        target=participant.participant_code,
        # PRV-02: the audit row carries the group + active flag, never
        # the master-roster name value.
        detail={"group_code": cohort.group_code, "active": participant.active},
    )
    await session.commit()
    await session.refresh(participant)
    return ParticipantOut(
        participant_code=participant.participant_code,
        cohort_code=cohort.group_code,
        display_name=participant.display_name,
        preferred_language=participant.preferred_language,
        active=participant.active,
        ivr_opt_in=participant.ivr_opt_in,
        ivr_consent_at_utc=participant.ivr_consent_at_utc,
    )


@router.patch(
    "/participants/{participant_code}",
    response_model=ParticipantOut,
    summary="Edit master-roster fields (display name, language, status; audited)",
)
async def patch_participant(
    participant_code: str,
    body: ParticipantPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ParticipantOut:
    """Partial edit of the admin-side roster fields only.

    The code and cohort are the roster keys and never move; consent and
    PIN keep their own dedicated endpoints. Only fields PRESENT in the
    body apply — an explicit null `display_name` clears the name (KDPA
    minimisation on request). The audit row records the touched field
    NAMES, never the name value (PRV-02: no names in logs).
    """
    participant = await session.scalar(
        select(Participant).where(
            Participant.participant_code == participant_code
        )
    )
    if participant is None:
        raise _missing("participant", participant_code)

    provided = body.model_fields_set
    touched: list[str] = []
    if "display_name" in provided:
        participant.display_name = body.display_name
        touched.append("display_name")
    if "preferred_language" in provided and body.preferred_language is not None:
        participant.preferred_language = body.preferred_language
        touched.append("preferred_language")
    if "status" in provided and body.status is not None:
        participant.active = body.status == "active"
        touched.append("active")

    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=PARTICIPANT_UPDATED,
        target=participant.participant_code,
        # Field names only — the name VALUE never enters the audit trail.
        detail={"fields": touched},
    )
    await session.commit()
    await session.refresh(participant)
    cohort_code = await session.scalar(
        select(Cohort.group_code).where(Cohort.id == participant.cohort_id)
    )
    return ParticipantOut(
        participant_code=participant.participant_code,
        cohort_code=cohort_code or "",
        display_name=participant.display_name,
        preferred_language=participant.preferred_language,
        active=participant.active,
        ivr_opt_in=participant.ivr_opt_in,
        ivr_consent_at_utc=participant.ivr_consent_at_utc,
        pin_display=participant.pin_display,
    )


@router.patch(
    "/participants/{participant_code}/ivr-consent",
    response_model=ParticipantOut,
    summary="Record or withdraw IVR consent (ADMIN only, audited)",
)
async def patch_participant_ivr_consent(
    participant_code: str,
    body: ParticipantConsentPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ParticipantOut:
    """Consent is voluntary and recorded separately from registration
    (§04). Recording stamps ivr_consent_at_utc; withdrawing clears the
    stamp — the audit row is the ledger and keeps the note."""
    participant = await session.scalar(
        select(Participant).where(
            Participant.participant_code == participant_code
        )
    )
    if participant is None:
        raise _missing("participant", participant_code)

    if body.ivr_opt_in:
        participant.ivr_opt_in = True
        participant.ivr_consent_at_utc = datetime.now(UTC)
    else:
        participant.ivr_opt_in = False
        participant.ivr_consent_at_utc = None
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=PARTICIPANT_IVR_CONSENT,
        target=participant.participant_code,
        detail={
            "ivr_opt_in": participant.ivr_opt_in,
            "note": body.consent_note,
        },
    )
    await session.commit()
    await session.refresh(participant)
    cohort_code = await session.scalar(
        select(Cohort.group_code).where(Cohort.id == participant.cohort_id)
    )
    return ParticipantOut(
        participant_code=participant.participant_code,
        cohort_code=cohort_code or "",
        display_name=participant.display_name,
        preferred_language=participant.preferred_language,
        active=participant.active,
        ivr_opt_in=participant.ivr_opt_in,
        ivr_consent_at_utc=participant.ivr_consent_at_utc,
        pin_display=participant.pin_display,
    )


@router.patch(
    "/participants/{participant_code}/pin",
    response_model=ParticipantOut,
    summary="Provision, rotate, or clear a participant's register PIN (audited)",
)
async def patch_participant_pin(
    participant_code: str,
    body: ParticipantPinPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> ParticipantOut:
    """The §04 "provisioned separately" path: PINs never enter through bulk
    imports — only this audited per-participant action. A null body clears
    the PIN (the register hides the affordance for that participant)."""
    participant = await session.scalar(
        select(Participant).where(
            Participant.participant_code == participant_code
        )
    )
    if participant is None:
        raise _missing("participant", participant_code)

    participant.pin_display = body.pin
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=PARTICIPANT_UPDATED,
        target=participant.participant_code,
        detail={"pin_provisioned": body.pin is not None},
    )
    await session.commit()
    await session.refresh(participant)
    cohort_code = await session.scalar(
        select(Cohort.group_code).where(Cohort.id == participant.cohort_id)
    )
    return ParticipantOut(
        participant_code=participant.participant_code,
        cohort_code=cohort_code or "",
        display_name=participant.display_name,
        preferred_language=participant.preferred_language,
        active=participant.active,
        ivr_opt_in=participant.ivr_opt_in,
        ivr_consent_at_utc=participant.ivr_consent_at_utc,
        pin_display=participant.pin_display,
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


# ----------------------------------------------------------------- deletes --
# Interlink integrity: real count/link queries in the same transaction as
# the delete; a blocked row answers 422 naming the blockers, and NOTHING
# cascades. The audit row written with each delete is the permanent ledger
# (there are no soft-delete columns).


@router.delete(
    "/communities/{community_code}",
    response_model=DeleteResult,
    summary="Delete a community (422 while cohorts or tablet devices reference it)",
)
async def delete_community(
    community_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    community = await session.scalar(
        select(Community).where(Community.community_code == community_code)
    )
    if community is None:
        raise _missing("community", community_code)

    # Real queries, never client assertions (§ interlink guards).
    cohort_codes = sorted(
        (
            await session.scalars(
                select(Cohort.group_code).where(Cohort.community_id == community.id)
            )
        ).all()
    )
    device_ids = sorted(
        (
            await session.scalars(
                select(TabletDevice.tablet_device_id).where(
                    TabletDevice.community_id == community.id
                )
            )
        ).all()
    )
    blockers: list[str] = []
    if cohort_codes:
        blockers.append(f"{len(cohort_codes)} cohort(s) [{', '.join(cohort_codes)}]")
    if device_ids:
        blockers.append(
            f"{len(device_ids)} assigned tablet device(s) [{', '.join(device_ids)}]"
        )
    if blockers:
        raise _blocked("community", community_code, blockers)

    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=COMMUNITY_DELETED,
        target=community.community_code,
        detail={
            "display_name": community.display_name,
            "cohorts": len(cohort_codes),
            "devices": len(device_ids),
        },
    )
    await _guarded_delete(session, community, "community", community_code)
    return DeleteResult(entity="community", code=community_code)


@router.delete(
    "/cohorts/{group_code}",
    response_model=DeleteResult,
    summary="Delete an empty cohort (422 while participants, facilitator "
    "assignments or tablets reference it)",
)
async def delete_cohort(
    group_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    cohort = await session.scalar(
        select(Cohort).where(Cohort.group_code == group_code)
    )
    if cohort is None:
        raise _missing("cohort", group_code)

    # Participants and facilitator assignments are real FK links.
    participant_codes = sorted(
        (
            await session.scalars(
                select(Participant.participant_code).where(
                    Participant.cohort_id == cohort.id
                )
            )
        ).all()
    )
    assignment_facilitators = sorted(
        (
            await session.scalars(
                select(Facilitator.facilitator_code)
                .join(
                    FacilitatorAssignment,
                    FacilitatorAssignment.facilitator_id == Facilitator.id,
                )
                .where(FacilitatorAssignment.cohort_id == cohort.id)
            )
        ).all()
    )
    # TabletDevice.group_cohort_id stores the group_code as a plain string
    # (not an FK), so the database alone will NOT stop this dangling link —
    # the guard has to.
    device_ids = sorted(
        (
            await session.scalars(
                select(TabletDevice.tablet_device_id).where(
                    TabletDevice.group_cohort_id == group_code
                )
            )
        ).all()
    )
    blockers: list[str] = []
    if participant_codes:
        blockers.append(
            f"{len(participant_codes)} participant(s) "
            f"[{', '.join(participant_codes)}]"
        )
    if assignment_facilitators:
        blockers.append(
            f"{len(assignment_facilitators)} facilitator assignment(s) "
            f"by [{', '.join(assignment_facilitators)}]"
        )
    if device_ids:
        blockers.append(
            f"{len(device_ids)} assigned tablet device(s) [{', '.join(device_ids)}]"
        )
    if blockers:
        raise _blocked("cohort", group_code, blockers)

    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=COHORT_DELETED,
        target=cohort.group_code,
        detail={
            "cohort_name": cohort.cohort_name,
            "participants": len(participant_codes),
            "assignments": len(assignment_facilitators),
            "devices": len(device_ids),
        },
    )
    await _guarded_delete(session, cohort, "cohort", group_code)
    return DeleteResult(entity="cohort", code=group_code)


@router.delete(
    "/facilitators/{facilitator_code}",
    response_model=DeleteResult,
    summary="Delete an unassigned facilitator (422 while any assignment "
    "row — current or historical — references it)",
)
async def delete_facilitator(
    facilitator_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    facilitator = await session.scalar(
        select(Facilitator).where(Facilitator.facilitator_code == facilitator_code)
    )
    if facilitator is None:
        raise _missing("facilitator", facilitator_code)

    # ANY assignment row blocks the delete: dropping the facilitator would
    # either destroy the preserved §03 replacement/transfer history or hit
    # the facilitator_assignments.facilitator_id FK.
    assigned_group_codes = sorted(
        (
            await session.scalars(
                select(Cohort.group_code)
                .join(
                    FacilitatorAssignment,
                    FacilitatorAssignment.cohort_id == Cohort.id,
                )
                .where(FacilitatorAssignment.facilitator_id == facilitator.id)
            )
        ).all()
    )
    if assigned_group_codes:
        raise _blocked(
            "facilitator",
            facilitator_code,
            [
                f"{len(assigned_group_codes)} assignment(s) in cohort(s) "
                f"[{', '.join(assigned_group_codes)}]"
            ],
        )

    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=FACILITATOR_DELETED,
        target=facilitator.facilitator_code,
        detail={
            "display_name": facilitator.display_name,
            "assignments": len(assigned_group_codes),
        },
    )
    await _guarded_delete(session, facilitator, "facilitator", facilitator_code)
    return DeleteResult(entity="facilitator", code=facilitator_code)


@router.delete(
    "/participants/{participant_code}",
    response_model=DeleteResult,
    summary="Delete one coded participant (no other table references it)",
)
async def delete_participant(
    participant_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    participant = await session.scalar(
        select(Participant).where(
            Participant.participant_code == participant_code
        )
    )
    if participant is None:
        raise _missing("participant", participant_code)

    # Verified in the models: no FK points at participants, and
    # synced_entities references are payload JSON only — a hard delete
    # removes exactly this row. The audit row preserves the code.
    cohort_code = await session.scalar(
        select(Cohort.group_code).where(Cohort.id == participant.cohort_id)
    )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=PARTICIPANT_DELETED,
        target=participant.participant_code,
        detail={"cohort_code": cohort_code, "active": participant.active},
    )
    await _guarded_delete(
        session, participant, "participant", participant_code
    )
    return DeleteResult(entity="participant", code=participant_code)
