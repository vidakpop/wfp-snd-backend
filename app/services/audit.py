"""Audit log capture, one row per security-relevant admin action.

Pattern (single, consistent): `record()` only adds the row to the CALLER's
session; the caller commits it in the same transaction as the state change
it describes. An audit row therefore never outlives a rolled-back action,
and it never commits half a change on its own.

Action codes are stable API-facing strings, append new ones, never rename
an existing code (the portal and exports match on them).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog

# Stable action codes (open set, additive only).
LOGIN_SUCCESS = "LOGIN_SUCCESS"
LOGIN_FAILED = "LOGIN_FAILED"
LOGOUT = "LOGOUT"
PASSWORD_CHANGED = "PASSWORD_CHANGED"
MFA_ENROLLED = "MFA_ENROLLED"
MFA_VERIFIED = "MFA_VERIFIED"
STAFF_CREATED = "STAFF_CREATED"
STAFF_ROLE_CHANGED = "STAFF_ROLE_CHANGED"
STAFF_SUSPENDED = "STAFF_SUSPENDED"
STAFF_REACTIVATED = "STAFF_REACTIVATED"
COMMUNITY_CREATED = "COMMUNITY_CREATED"
COMMUNITY_PATCHED = "COMMUNITY_PATCHED"
COMMUNITY_DELETED = "COMMUNITY_DELETED"
COHORT_UPDATED = "COHORT_UPDATED"
COHORT_DELETED = "COHORT_DELETED"
FACILITATOR_UPDATED = "FACILITATOR_UPDATED"
FACILITATOR_DELETED = "FACILITATOR_DELETED"
PARTICIPANT_CREATED = "PARTICIPANT_CREATED"
PARTICIPANT_UPDATED = "PARTICIPANT_UPDATED"
PARTICIPANT_DELETED = "PARTICIPANT_DELETED"
PARTICIPANT_IVR_CONSENT = "PARTICIPANT_IVR_CONSENT"
DEVICE_ASSIGNED = "DEVICE_ASSIGNED"
DEVICE_REVOKED = "DEVICE_REVOKED"
DEVICE_RESTORED = "DEVICE_RESTORED"
DEVICE_TOKEN_MINTED = "DEVICE_TOKEN_MINTED"
DEVICE_ENROLLED = "DEVICE_ENROLLED"
DEVICE_ENROLMENT_REJECTED = "DEVICE_ENROLMENT_REJECTED"
BULK_IMPORT = "BULK_IMPORT"
EXPORT_GENERATED = "EXPORT_GENERATED"
ALERT_ACKNOWLEDGED = "ALERT_ACKNOWLEDGED"
ALERT_RESOLVED = "ALERT_RESOLVED"
MODULE_CREATED = "MODULE_CREATED"
MODULE_UPDATED = "MODULE_UPDATED"
MODULE_PUBLISHED = "MODULE_PUBLISHED"
GAME_ADDED = "GAME_ADDED"
GAME_UPDATED = "GAME_UPDATED"
GAME_REMOVED = "GAME_REMOVED"
SCREEN_CREATED = "SCREEN_CREATED"
SCREEN_UPDATED = "SCREEN_UPDATED"
SCREEN_REMOVED = "SCREEN_REMOVED"
ASSET_UPSERTED = "ASSET_UPSERTED"
ASSET_DELETED = "ASSET_DELETED"
LANGUAGE_ADDED = "LANGUAGE_ADDED"
LANGUAGE_UPDATED = "LANGUAGE_UPDATED"
LANGUAGE_REMOVED = "LANGUAGE_REMOVED"
SUPPORT_CONTACT_ADDED = "SUPPORT_CONTACT_ADDED"
SUPPORT_CONTACT_UPDATED = "SUPPORT_CONTACT_UPDATED"
SUPPORT_CONTACT_REMOVED = "SUPPORT_CONTACT_REMOVED"


async def record(
    session: AsyncSession,
    *,
    actor_email: str,
    actor_role: str,
    action: str,
    target: str | None = None,
    detail: dict | None = None,
) -> None:
    """Queue one audit row on the caller's session (caller commits)."""
    session.add(
        AuditLog(
            actor_email=actor_email,
            actor_role=actor_role,
            action=action,
            target=target,
            detail=detail,
        )
    )
