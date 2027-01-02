"""API v1 router assembly. Domain modules own their routes; this file
only wires them together (additive-only)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import (
    admin_actions,
    admin_audit,
    admin_auth,
    admin_bulk,
    admin_content,
    admin_exports,
    admin_programme,
    admin_roster,
    admin_staff,
    admin_stubs,
    admin_support,
    device_auth,
    device_enrolment,
    health,
    ivr,
    packages,
    reports,
    roster,
    sync,
)

router = APIRouter()

# admin_exports precedes admin_programme on purpose: its literal
# /admin/{entity}/export.xlsx paths must be matched before the
# /admin/{entity}/{code} parameterised reads (FastAPI matches routes
# in registration order, not by specificity).
for _r in (
    health.router,
    device_auth.router,
    device_enrolment.router,
    admin_auth.router,
    admin_staff.router,
    admin_audit.router,
    admin_exports.router,
    admin_programme.router,
    admin_actions.router,
    admin_roster.router,
    admin_bulk.router,
    admin_content.router,
    admin_support.router,
    admin_stubs.router,
    sync.router,
    packages.router,
    roster.router,
    reports.router,
    ivr.router,
):
    router.include_router(_r)
