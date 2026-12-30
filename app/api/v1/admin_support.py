"""Admin support-contacts API — the offline help directory.

The official service numbers the tablet surfaces for help and referrals
(CHP, clinic, safeguarding, SND office). Institutional contacts, not
participant PII: the phone is stored in full because the tablet dials
it. Reads open to both admin roles; writes ADMIN-only, all audited
(SUPPORT_CONTACT_ADDED / UPDATED / REMOVED). Scope is programme-wide
(global) or one community; community-scoped rows must reference a real
community (the API 422s naming the unknown code, never silently
de-scoping). Retire via status=inactive; delete is allowed — the
directory is operational data, not a ledger.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    require_admin_role,
)
from app.models import Community, SupportContact
from app.schemas.admin_programme import (
    DeleteResult,
    SupportContactAddRequest,
    SupportContactOut,
    SupportContactPatchRequest,
)
from app.services.audit import (
    SUPPORT_CONTACT_ADDED,
    SUPPORT_CONTACT_REMOVED,
    SUPPORT_CONTACT_UPDATED,
    record,
)

router = APIRouter(prefix="/admin", tags=["admin-support"])

_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)
_admin_write = require_admin_role(ROLE_ADMIN)


def _contact_out(row: SupportContact) -> SupportContactOut:
    return SupportContactOut(
        contact_id=row.contact_id,
        role=row.role,
        scope_type=row.scope_type,  # type: ignore[arg-type]
        community_code=row.community_code,
        phone=row.phone,
        escalation_phone=row.escalation_phone,
        languages=[lang.strip() for lang in row.languages.split(",") if lang.strip()],
        operating_hours=row.operating_hours,
        active_from=row.active_from,
        active_to=row.active_to,
        display_priority=row.display_priority,
        status=row.status,  # type: ignore[arg-type]
        updated_at_utc=row.updated_at_utc,
    )


async def _validate_scope(
    session: AsyncSession, scope_type: str, community_code: str | None
) -> None:
    if scope_type == "community":
        if not community_code:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A community-scoped contact needs community_code.",
            )
        known = await session.scalar(
            select(Community).where(Community.community_code == community_code)
        )
        if known is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Community {community_code!r} does not exist.",
            )
    elif community_code:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A global contact cannot be scoped to a community — drop community_code.",
        )


@router.get(
    "/support-contacts",
    response_model=list[SupportContactOut],
    summary="Help directory (both roles; scope filter, display order)",
)
async def list_support_contacts(
    scope: str | None = None,
    community: str | None = None,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[SupportContactOut]:
    stmt = select(SupportContact).order_by(
        SupportContact.display_priority, SupportContact.contact_id
    )
    if scope is not None:
        stmt = stmt.where(SupportContact.scope_type == scope)
    if community is not None:
        stmt = stmt.where(SupportContact.community_code == community)
    rows = (await session.scalars(stmt)).all()
    return [_contact_out(r) for r in rows]


@router.post(
    "/support-contacts",
    response_model=SupportContactOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add a help-directory contact (ADMIN only)",
)
async def add_support_contact(
    body: SupportContactAddRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> SupportContactOut:
    clash = await session.get(SupportContact, body.contact_id)
    if clash is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Contact {body.contact_id!r} already exists in the directory.",
        )
    await _validate_scope(session, body.scope_type, body.community_code)
    row = SupportContact(
        contact_id=body.contact_id,
        role=body.role,
        scope_type=body.scope_type,
        community_code=body.community_code if body.scope_type == "community" else None,
        phone=body.phone,
        escalation_phone=body.escalation_phone,
        languages=",".join(body.languages) if body.languages else "samburu",
        operating_hours=body.operating_hours,
        active_from=body.active_from,
        active_to=body.active_to,
        display_priority=body.display_priority,
        status="active",
    )
    session.add(row)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=SUPPORT_CONTACT_ADDED,
        target=body.contact_id,
        detail={"role": body.role, "scope": body.scope_type},
    )
    await session.commit()
    await session.refresh(row)
    return _contact_out(row)


async def _get_contact_or_404(
    session: AsyncSession, contact_id: str
) -> SupportContact:
    row = await session.get(SupportContact, contact_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Contact {contact_id!r} not found in the directory.",
        )
    return row


@router.patch(
    "/support-contacts/{contact_id}",
    response_model=SupportContactOut,
    summary="Edit a contact (ADMIN only; scope is fixed at create)",
)
async def patch_support_contact(
    contact_id: str,
    body: SupportContactPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> SupportContactOut:
    row = await _get_contact_or_404(session, contact_id)
    if all(v is None for v in body.model_dump().values()):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    changed: list[str] = []
    if body.role is not None:
        row.role = body.role
        changed.append("role")
    if body.phone is not None:
        row.phone = body.phone
        changed.append("phone")
    if body.escalation_phone is not None:
        row.escalation_phone = body.escalation_phone
        changed.append("escalation_phone")
    if body.languages is not None:
        row.languages = ",".join(body.languages) if body.languages else "samburu"
        changed.append("languages")
    if body.operating_hours is not None:
        row.operating_hours = body.operating_hours
        changed.append("operating_hours")
    if body.active_from is not None:
        row.active_from = body.active_from
        changed.append("active_from")
    if body.active_to is not None:
        row.active_to = body.active_to
        changed.append("active_to")
    if body.display_priority is not None:
        row.display_priority = body.display_priority
        changed.append(f"priority={body.display_priority}")
    if body.status is not None:
        row.status = body.status
        changed.append(f"status={body.status}")
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=SUPPORT_CONTACT_UPDATED,
        target=row.contact_id,
        detail={"changed": changed},
    )
    await session.commit()
    await session.refresh(row)
    return _contact_out(row)


@router.delete(
    "/support-contacts/{contact_id}",
    response_model=DeleteResult,
    summary="Remove a contact from the directory (ADMIN only)",
)
async def delete_support_contact(
    contact_id: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> DeleteResult:
    row = await _get_contact_or_404(session, contact_id)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=SUPPORT_CONTACT_REMOVED,
        target=row.contact_id,
        detail={"role": row.role},
    )
    await session.delete(row)
    await session.commit()
    return DeleteResult(entity="support_contact", code=row.contact_id)
