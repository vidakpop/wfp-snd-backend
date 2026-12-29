"""Audit log reader — paginated, newest first.

Both admin roles may read the audit trail (WFP receives reviewed
aggregates; ME_READONLY is the research/monitoring read role). The trail
itself is append-only: nothing in this module writes it — capture happens
at each action site via app/services/audit.py.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    require_admin_role,
)
from app.models import AuditLog
from app.schemas.admin_accounts import AuditLogOut

router = APIRouter(prefix="/admin", tags=["admin-audit"])

_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)


@router.get(
    "/audit",
    response_model=list[AuditLogOut],
    summary="Audit trail (?limit= &offset=, default limit 50, max 200, newest first)",
)
async def list_audit(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> list[AuditLogOut]:
    rows = (
        await session.scalars(
            select(AuditLog)
            .order_by(AuditLog.occurred_at_utc.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [
        AuditLogOut(
            id=row.id,
            occurred_at_utc=row.occurred_at_utc,
            actor_email=row.actor_email,
            actor_role=row.actor_role,
            action=row.action,
            target=row.target,
            detail=row.detail,
        )
        for row in rows
    ]
