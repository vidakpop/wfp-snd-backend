"""Excel report exports — real workbooks from the live database.

Both admin roles may download (WFP receives reviewed aggregates;
ME_READONLY is the research/monitoring read role). The workbooks are
generated on demand and stamped with the UTC generation time.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import (
    ROLE_ADMIN,
    ROLE_ME_READONLY,
    Principal,
    require_admin_role,
)
from app.services.audit import EXPORT_GENERATED, record
from app.services.excel_exports import (
    build_me_comprehensive,
    build_wfp_simplified,
    gather_me_comprehensive_data,
    gather_wfp_simplified_data,
)

router = APIRouter(prefix="/reports", tags=["reports"])

_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)

_XLSX_HEADERS = {
    "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "Content-Disposition": 'attachment; filename="wfp-snd-export.xlsx"',
}


@router.get(
    "/wfp-simplified.xlsx",
    summary="Simplified 2-Tab WFP Participant Metrics workbook",
)
async def report_wfp_simplified(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    """Monthly summary tab + coded participant log (codes only, §04)."""
    summary, participants = await gather_wfp_simplified_data(session)
    content = build_wfp_simplified(summary, participants)
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=EXPORT_GENERATED,
        target="wfp-simplified.xlsx",
        detail={"report": "wfp_simplified"},
    )
    await session.commit()
    return Response(content=content, headers=_XLSX_HEADERS)


@router.get(
    "/me-comprehensive.xlsx",
    summary="Full multi-tab M&E workbook (roster, fleet, alerts, audit trail)",
)
async def report_me_comprehensive(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    """Communities, cohorts, facilitators, participants, devices,
    alerts and the alert audit trail — one sheet each."""
    data = await gather_me_comprehensive_data(session)
    content = build_me_comprehensive(
        communities=data["communities"],
        cohorts=data["cohorts"],
        facilitators=data["facilitators"],
        participants=data["participants"],
        devices=data["devices"],
        alerts=data["alerts"],
        alert_events=data["alert_events"],
    )
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=EXPORT_GENERATED,
        target="me-comprehensive.xlsx",
        detail={"report": "me_comprehensive"},
    )
    await session.commit()
    return Response(content=content, headers=_XLSX_HEADERS)
