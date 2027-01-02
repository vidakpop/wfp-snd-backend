"""Device-facing roster manifest, the tablet's pull-and-cache truth.

The tablet asks for this on every online sync cycle and refreshes its local
SQLCipher roster ONLY when the version hash changed (offline weeks keep the
cached roster, spec §6). Everything the facilitator touches at login and in
the register flows from here:

  facilitator code -> login keypad verification (offline, local)
  groups           -> audience cards + "Change group" picker
  participants     -> attendance register rows (PIN optional per person)
  features         -> register affordances actually provisioned by admin

An empty ``facilitators`` list means the admin has not linked this tablet to
a facilitator yet; the tablet keeps its preloaded fixtures (honest no-wipe
guard: an unprovisioned device must never lose its working roster).
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Principal, require_device
from app.models import (
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    SupportContact,
    TabletDevice,
)
from app.schemas.roster import (
    RosterFacilitator,
    RosterFeatures,
    RosterGroup,
    RosterManifest,
    RosterParticipant,
    RosterSupportContact,
)

router = APIRouter(prefix="/roster", tags=["roster"])


def _participant_label(code: str) -> str:
    """'GRP-SMBC-MIL-01-P03' -> 'Participant 03'; unknown shapes keep the code."""
    tail = code.rsplit("-", 1)[-1]
    digits = tail[1:] if tail[:1] == "P" and tail[1:].isdigit() else tail
    if digits.isdigit():
        return f"Participant {digits}"
    return code


async def _support_contacts(
    db: AsyncSession, community_ids: set[str]
) -> list[RosterSupportContact]:
    """The Help numbers in use today for these communities, in display order."""
    own = select(Community.community_code).where(Community.id.in_(community_ids))
    rows = await db.scalars(
        select(SupportContact)
        .where(
            SupportContact.status == "active",
            or_(
                SupportContact.scope_type == "global",
                SupportContact.community_code.in_(own),
            ),
        )
        .order_by(SupportContact.display_priority, SupportContact.contact_id)
    )
    today = datetime.now(UTC).date().isoformat()
    return [
        RosterSupportContact(
            role=c.role,
            phone=c.phone,
            escalation_phone=c.escalation_phone or None,
            operating_hours=c.operating_hours,
        )
        for c in rows
        if (c.active_from or today) <= today <= (c.active_to or today)
    ]


def _manifest_version(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


@router.get(
    "/manifest",
    response_model=RosterManifest,
    summary="Roster pull for this tablet (version-gated; cache offline)",
)
async def roster_manifest(
    request: Request,
    client_version: str | None = Query(
        default=None, description="The roster_version the tablet currently caches"
    ),
    principal: Principal = Depends(require_device),
) -> RosterManifest:
    db: AsyncSession = request.state.db

    # Facilitators linked to this tablet (device custody, admin §03).
    facilitator_rows = (
        await db.scalars(
            select(Facilitator).where(Facilitator.device_id == principal.subject)
        )
    ).all()

    facilitator_ids = [f.id for f in facilitator_rows]
    group_rows: list[Cohort] = []
    if facilitator_ids:
        group_rows = (
            await db.scalars(
                select(Cohort)
                .join(
                    FacilitatorAssignment,
                    FacilitatorAssignment.cohort_id == Cohort.id,
                )
                .where(
                    FacilitatorAssignment.facilitator_id.in_(facilitator_ids),
                    FacilitatorAssignment.is_current.is_(True),
                )
                .order_by(Cohort.group_code)
            )
        ).all()

    cohort_ids = [c.id for c in group_rows]
    participant_rows: list[Participant] = []
    if cohort_ids:
        participant_rows = (
            await db.scalars(
                select(Participant)
                .where(Participant.cohort_id.in_(cohort_ids))
                .order_by(Participant.participant_code)
            )
        ).all()

    cohort_group_code = {c.id: c.group_code for c in group_rows}
    participants = [
        RosterParticipant(
            participant_code=p.participant_code,
            group_code=cohort_group_code[p.cohort_id],
            display_label=_participant_label(p.participant_code),
            display_name=p.display_name,
            pin=p.pin_display,
            ivr_linked=bool(p.ivr_opt_in and p.msisdn_hash),
            active=p.active,
        )
        for p in participant_rows
        if p.active  # inactive participants drop off the register
    ]
    features = RosterFeatures(
        participant_pins=any(p.pin for p in participants),
        # Programme-level IVR switch; wired to a settings row when the
        # programme-settings feature lands (admin §07 IVR is provisioned).
        ivr_linkage=True,
    )
    contacts = await _support_contacts(db, {c.community_id for c in group_rows})
    payload = {
        "facilitators": [
            {
                "code": f.login_code,
                "reference": f.facilitator_code,
                "display_name": f.display_name,
                "status": f.status,
            }
            for f in sorted(facilitator_rows, key=lambda f: f.facilitator_code)
        ],
        "groups": [
            {
                "group_code": c.group_code,
                "audience": c.audience,
                "display_name": c.cohort_name,
                "active": c.active,
            }
            for c in group_rows
        ],
        "participants": [p.model_dump() for p in participants],
        "support_contacts": [c.model_dump() for c in contacts],
        "features": features.model_dump(),
    }
    version = _manifest_version(payload)

    # Fleet truth (admin §08): the device row records what this tablet caches.
    device = await db.get(TabletDevice, principal.subject)
    if device is not None:
        device.roster_version = version
        device.last_seen_at_utc = datetime.now(UTC)
        await db.commit()

    if client_version is not None and client_version == version:
        return RosterManifest(
            roster_version=version, changed=False, features=features
        )
    return RosterManifest(
        roster_version=version,
        changed=True,
        facilitators=[RosterFacilitator(**f) for f in payload["facilitators"]],
        groups=[RosterGroup(**g) for g in payload["groups"]],
        participants=participants,
        support_contacts=contacts,
        features=features,
    )
