"""Per-entity roster exports — one-sheet workbooks for the portal buttons.

Same access rule as reports.py: both admin roles may download (WFP
receives reviewed aggregates; ME_READONLY is the research/monitoring
read role). Each endpoint renders one sheet over the live database and
audits EXPORT_GENERATED with the artifact in target and the entity in
detail (reports.py pattern).

Privacy (§04/KDPA): participants appear as opaque codes only — names,
phone numbers and msisdn_hash never leave the database in any export.

Route order: these literal /export.xlsx paths must be registered BEFORE
admin_programme's /{code} routes (FastAPI matches in registration
order), so admin_exports precedes admin_programme in api/v1/__init__.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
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
    build_cohorts_export,
    build_communities_export,
    build_devices_export,
    build_facilitators_export,
    build_group_roster_export,
    build_participants_export,
)

router = APIRouter(prefix="/admin", tags=["admin-exports"])

# Exports are reads: both admin roles may download (reports precedent).
_admin_read = require_admin_role(ROLE_ADMIN, ROLE_ME_READONLY)

_XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(content: bytes, entity: str) -> Response:
    return Response(
        content=content,
        headers={
            "Content-Type": _XLSX_CONTENT_TYPE,
            "Content-Disposition": f'attachment; filename="{entity}-export.xlsx"',
        },
    )


async def _audit_export(
    session: AsyncSession, principal: Principal, entity: str
) -> None:
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=EXPORT_GENERATED,
        target=f"{entity}-export.xlsx",
        detail={"report": entity},
    )
    await session.commit()


@router.get(
    "/communities/export.xlsx",
    summary="One-sheet communities export (registry + cohort/device counts)",
)
async def export_communities(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    content = await build_communities_export(session)
    await _audit_export(session, principal, "communities")
    return _xlsx_response(content, "communities")


@router.get(
    "/participants/export.xlsx",
    summary="One-sheet coded participants export (codes only — no PII)",
)
async def export_participants(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    content = await build_participants_export(session)
    await _audit_export(session, principal, "participants")
    return _xlsx_response(content, "participants")


@router.get(
    "/facilitators/export.xlsx",
    summary="One-sheet facilitator roster export (current cohorts joined)",
)
async def export_facilitators(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    content = await build_facilitators_export(session)
    await _audit_export(session, principal, "facilitators")
    return _xlsx_response(content, "facilitators")


@router.get(
    "/cohorts/{group_code}/roster.xlsx",
    summary=(
        "Call-out roster for one group — the one RESTRICTED name-bearing"
        " export (master roster, PRV-02); audited on download"
    ),
)
async def export_group_roster(
    group_code: str,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    content = await build_group_roster_export(session, group_code)
    if content is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"cohort {group_code!r} not found",
        )
    await _audit_export(session, principal, f"cohort-roster-{group_code}")
    return _xlsx_response(content, f"roster-{group_code}")


@router.get(
    "/cohorts/export.xlsx",
    summary="One-sheet cohorts export (community, facilitator, schedule)",
)
async def export_cohorts(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    content = await build_cohorts_export(session)
    await _audit_export(session, principal, "cohorts")
    return _xlsx_response(content, "cohorts")


@router.get(
    "/devices/export.xlsx",
    summary="One-sheet tablet fleet export (registry facts + sync health)",
)
async def export_devices(
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_read,
) -> Response:
    content = await build_devices_export(session)
    await _audit_export(session, principal, "devices")
    return _xlsx_response(content, "devices")
