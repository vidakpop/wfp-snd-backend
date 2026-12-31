"""Typed delivery projections — the admin read side of tablet sync.

synced_entities is the idempotent landing zone (every tablet row verbatim,
JSON payload, single-writer latest-snapshot-wins). The admin console
cannot report off raw JSON: these projections normalise the two wire
tables the console reads — `sessions` → SessionRecord, `attendance_records`
→ AttendanceRecord — inside the SAME transaction as the landing write.

Rules (mirroring ingest semantics, spec §7.3 / §9.1):
- Keyed by the wire entity_uuid; an upsert never duplicates a row.
- Latest CONTENT wins: the ingest caller only invokes the projection for
  inserted or updated snapshots — strictly-older snapshots are skipped
  upstream, so the projection can never regress.
- Tolerant extraction: the wire shapes evolve additively; absent or
  wrongly-typed fields project to NULL. The ingest validates the envelope
  (timestamp/monotonic/boot); the projection trusts payload keys.
- Raw PII policy (§04): attendance carries only the masked IVR mobile —
  `ivr_mobile_local` is stripped on the tablet before it ever syncs, and
  this projection never looks for it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AttendanceRecord, SessionRecord

INSERTED = "inserted"
UPDATED = "updated"
STALE = "stale"


def _as_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    return None


def session_fields(payload: dict) -> dict[str, Any]:
    """Column values for a SessionRecord from a wire `sessions` payload."""
    return {
        "device_profile": _as_str(payload.get("device_profile")),
        "delivery_mode": _as_str(payload.get("delivery_mode")),
        "audience_track": _as_str(payload.get("audience_track")),
        "module_id": _as_str(payload.get("module_id")),
        "content_version": _as_str(payload.get("content_version")),
        "facilitator_code": _as_str(payload.get("facilitator_code")),
        "group_cohort_id": _as_str(payload.get("group_cohort_id")),
        "participant_user_id": _as_int(payload.get("participant_user_id")),
        "attendees_registered_count": _as_int(
            payload.get("attendees_registered_count")
        ),
        "attendees_guest_count": _as_int(payload.get("attendees_guest_count")),
        "session_date_local": _as_str(payload.get("session_date_local")),
        "started_at_local": _as_str(payload.get("started_at_local")),
        "ended_at_local": _as_str(payload.get("ended_at_local")),
        "active_duration_sec": _as_int(payload.get("active_duration_sec")),
        "paused_duration_sec": _as_int(payload.get("paused_duration_sec")),
        "start_monotonic_ms": _as_int(payload.get("start_monotonic_ms")),
        "boot_sequence_id": _as_int(payload.get("boot_sequence_id")),
        "completion_status": _as_str(payload.get("completion_status")),
        "recap_video_completed": _as_bool(payload.get("recap_video_completed")),
        "support_requested": _as_bool(payload.get("support_requested")),
        "quiz_score_pct": _as_float(payload.get("quiz_score_pct")),
    }


def attendance_fields(payload: dict) -> dict[str, Any]:
    """Column values for an AttendanceRecord from a wire payload.

    `session_uuid` is the join key (NOT NULL): the wire always carries it;
    a malformed payload without it projects to "" — visible as a broken
    join rather than a silent drop.
    """
    return {
        "session_uuid": _as_str(payload.get("session_uuid")) or "",
        "group_cohort_id": _as_str(payload.get("group_cohort_id")),
        "participant_code": _as_str(payload.get("participant_code")),
        "display_label": _as_str(payload.get("display_label")),
        "present": _as_bool(payload.get("present")),
        "pin_display": _as_str(payload.get("pin_display")),
        "ivr_linked": _as_bool(payload.get("ivr_linked")),
        "ivr_mobile_masked": _as_str(payload.get("ivr_mobile_masked")),
        "ivr_link_consent": _as_bool(payload.get("ivr_link_consent")),
        "recorded_at_local": _as_str(payload.get("recorded_at_local")),
        "monotonic_ms": _as_int(payload.get("monotonic_ms")),
        "boot_sequence_id": _as_int(payload.get("boot_sequence_id")),
    }


async def project_session(
    db: AsyncSession,
    entity_uuid: str,
    tablet_device_id: str | None,
    payload: dict,
    verified_utc: datetime | None,
    trust_status: str,
) -> None:
    """Upsert the SessionRecord projection for a wire `sessions` row."""
    values = session_fields(payload)
    existing = await db.get(SessionRecord, entity_uuid)
    if existing is None:
        db.add(
            SessionRecord(
                session_uuid=entity_uuid,
                tablet_device_id=tablet_device_id,
                clock_trust_status=trust_status,
                server_verified_utc=verified_utc,
                projected_at_utc=datetime.now(UTC),
                **values,
            )
        )
    else:
        for column, value in values.items():
            setattr(existing, column, value)
        existing.tablet_device_id = tablet_device_id
        existing.clock_trust_status = trust_status
        existing.server_verified_utc = verified_utc
        existing.projected_at_utc = datetime.now(UTC)
    await db.flush()


async def project_attendance(
    db: AsyncSession,
    entity_uuid: str,
    tablet_device_id: str | None,
    payload: dict,
    verified_utc: datetime | None,
    trust_status: str,
) -> None:
    """Upsert the AttendanceRecord projection for a wire row."""
    values = attendance_fields(payload)
    existing = await db.get(AttendanceRecord, entity_uuid)
    if existing is None:
        db.add(
            AttendanceRecord(
                attendance_uuid=entity_uuid,
                tablet_device_id=tablet_device_id,
                clock_trust_status=trust_status,
                server_verified_utc=verified_utc,
                projected_at_utc=datetime.now(UTC),
                **values,
            )
        )
    else:
        for column, value in values.items():
            setattr(existing, column, value)
        existing.tablet_device_id = tablet_device_id
        existing.clock_trust_status = trust_status
        existing.server_verified_utc = verified_utc
        existing.projected_at_utc = datetime.now(UTC)
    await db.flush()


PROJECTED_ENTITIES = {
    "sessions": project_session,
    "attendance_records": project_attendance,
}
