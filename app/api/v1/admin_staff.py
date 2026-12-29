"""Admin staff account management — list, create, role change, suspend.

Contract:
- ROLE_ADMIN only (ME_READONLY gets 403 on every route here): staff
  administration is a privileged operation. The audit trail itself stays
  readable by both roles via GET /admin/audit (admin_audit.py).
- Created accounts get an initial password that must satisfy the same
  policy as self-service password change; the owner rotates it via
  POST /auth/me/password. Admin-driven password RESETS are out of scope
  for this pass (planned follow-up ticket).
- Self-protection: an admin cannot change their own role or activation
  state (422) — no accidental demotion/lockout of the acting admin.
- Suspended staff (is_active=false) are refused at login (admin_auth.py);
  already-issued tokens remain valid until their normal expiry.
- Every state change is audited (STAFF_CREATED / STAFF_ROLE_CHANGED /
  STAFF_SUSPENDED / STAFF_REACTIVATED) — one row per changed aspect.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    Principal,
    hash_password,
    require_admin_role,
)
from app.models import AdminUser
from app.schemas.admin_accounts import (
    StaffCreateRequest,
    StaffOut,
    StaffPatchRequest,
)
from app.services.audit import (
    STAFF_CREATED,
    STAFF_REACTIVATED,
    STAFF_ROLE_CHANGED,
    STAFF_SUSPENDED,
    record,
)

router = APIRouter(prefix="/admin", tags=["admin-staff"])

_admin_write = require_admin_role(ROLE_ADMIN)


def _staff_out(user: AdminUser) -> StaffOut:
    return StaffOut(
        id=user.id,
        email=user.email,
        role=user.role,  # type: ignore[arg-type]  # DB values are written here
        status="active" if user.is_active else "suspended",
        mfa_enabled=user.mfa_enabled,
        created_at_utc=user.created_at_utc,
    )


@router.get(
    "/staff",
    response_model=list[StaffOut],
    summary="List staff accounts (ADMIN only)",
)
async def list_staff(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> list[StaffOut]:
    users = (
        await session.scalars(select(AdminUser).order_by(AdminUser.created_at_utc))
    ).all()
    return [_staff_out(u) for u in users]


@router.post(
    "/staff",
    response_model=StaffOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a staff account (initial password, never echoed)",
)
async def create_staff(
    body: StaffCreateRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> StaffOut:
    email = body.email.strip().lower()
    existing = await session.scalar(select(AdminUser).where(AdminUser.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"staff account {email!r} already exists",
        )
    user = AdminUser(
        email=email,
        password_hash=hash_password(body.initial_password),
        role=body.role,
        is_active=True,
    )
    session.add(user)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=STAFF_CREATED,
        target=email,
        detail={"role": body.role},
    )
    await session.commit()
    await session.refresh(user)
    return _staff_out(user)


@router.patch(
    "/staff/{staff_id}",
    response_model=StaffOut,
    summary="Change a staff role and/or suspend/reactivate (never your own)",
)
async def patch_staff(
    staff_id: str,
    body: StaffPatchRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> StaffOut:
    user = await session.get(AdminUser, staff_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"staff account {staff_id!r} not found",
        )
    if user.email == principal.subject and (body.role is not None or body.is_active is not None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Admins cannot change their own role or activation state",
        )
    if body.role is None and body.is_active is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No editable fields supplied",
        )
    if body.role is not None and body.role != user.role:
        user.role = body.role
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=STAFF_ROLE_CHANGED,
            target=user.email,
            detail={"new_role": body.role},
        )
    if body.is_active is not None and body.is_active != user.is_active:
        user.is_active = body.is_active
        await record(
            session,
            actor_email=principal.subject,
            actor_role=principal.role,
            action=STAFF_SUSPENDED if not body.is_active else STAFF_REACTIVATED,
            target=user.email,
        )
    await session.commit()
    await session.refresh(user)
    return _staff_out(user)
