"""Bulk roster imports — facilitator, participant and community CSV uploads.

Contract:
- Header contract = the portal upload templates (required columns
  validated server-side; the portal also validates client-side).
- Per-row results: one row never blocks the file — every row is
  reported as created/updated/error with the server's reason.
  Participant codes are upsert keys: re-importing the same file
  updates in place and creates zero duplicates. Facilitators and
  communities are create-only: an existing code is a row error,
  never a silent overwrite.
- Privacy (§04/KDPA): a `pin` column is rejected outright; IVR phone
  numbers are stored only as salted hashes, and consent (ivr_opt_in)
  is NEVER assumed from an import — it is recorded separately.
- Writes require ROLE_ADMIN.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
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
    BulkImportRequest,
    BulkImportResult,
    BulkRowResult,
)
from app.services.audit import BULK_IMPORT, record

router = APIRouter(prefix="/admin", tags=["admin-bulk"])

_admin_write = require_admin_role(ROLE_ADMIN)

_FAC_REQUIRED = (
    "facilitator_id",
    "staff_reference",
    "community_id",
    "group_id",
    "languages",
    "status",
    "valid_from",
)
_FAC_STATUSES = {"active", "on_leave", "inactive"}
_PART_REQUIRED = ("participant_code", "community", "group", "audience", "language", "status")
_COMM_REQUIRED = ("community_id", "display_name")
# Same code shape the single-create endpoint enforces via CODE_FIELD.
_CODE_RE = re.compile(r"^[A-Z0-9-]{3,32}$")
_ACTIVE_TRUE = {"true", "1", "yes"}
_ACTIVE_FALSE = {"false", "0", "no"}


def _read_rows(csv_text: str, required: tuple[str, ...]) -> list[dict[str, str]]:
    """Parse CSV text → list of row dicts (lowercased header keys)."""
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    if reader.fieldnames is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The file has no header row",
        )
    header = [h.strip().lower() for h in reader.fieldnames]
    missing = [c for c in required if c not in header]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Missing required columns: {', '.join(missing)}",
        )
    rows: list[dict[str, str]] = []
    for raw in reader:
        row = {
            (k.strip().lower()): (v or "").strip() if isinstance(v, str) else ""
            for k, v in raw.items()
            if k is not None
        }
        rows.append(row)
    return rows


@router.post(
    "/facilitators/bulk",
    response_model=BulkImportResult,
    status_code=status.HTTP_201_CREATED,
    summary="Bulk import facilitators from CSV (per-row results)",
)
async def bulk_facilitators(
    body: BulkImportRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> BulkImportResult:
    rows = _read_rows(body.csv, _FAC_REQUIRED)
    results: list[BulkRowResult] = []
    created = 0

    for i, row in enumerate(rows, start=2):  # header is row 1
        code = row["facilitator_id"]
        try:
            if not code:
                raise ValueError("facilitator_id is empty")
            community = await session.scalar(
                select(Community).where(Community.community_code == row["community_id"])
            )
            if community is None:
                raise ValueError(f"community {row['community_id']!r} not found")
            cohort = await session.scalar(
                select(Cohort).where(Cohort.group_code == row["group_id"])
            )
            if cohort is None:
                raise ValueError(f"group {row['group_id']!r} not found")
            if cohort.community_id != community.id:
                raise ValueError(
                    f"group {row['group_id']!r} does not belong to "
                    f"community {row['community_id']!r}"
                )
            if row["status"] not in _FAC_STATUSES:
                raise ValueError(
                    f"status must be one of {', '.join(sorted(_FAC_STATUSES))}"
                )
            dup = await session.scalar(
                select(Facilitator).where(Facilitator.facilitator_code == code)
            )
            if dup is not None:
                raise ValueError(f"facilitator {code!r} already exists")

            device_id = row.get("device_id") or None
            if device_id is not None:
                device = await session.get(TabletDevice, device_id)
                if device is None:
                    raise ValueError(f"device {device_id!r} not found")

            languages = row["languages"].replace(";", ",")
            facilitator = Facilitator(
                facilitator_code=code,
                display_name=row.get("display_name") or row["staff_reference"],
                email=row.get("email") or None,
                languages=languages,
                status=row["status"],
                device_id=device_id,
                staff_reference=row["staff_reference"] or None,
            )
            session.add(facilitator)
            await session.flush()  # facilitator.id before the assignment

            valid_to = row.get("valid_to") or None
            session.add(
                FacilitatorAssignment(
                    facilitator_id=facilitator.id,
                    cohort_id=cohort.id,
                    valid_from=row["valid_from"],
                    valid_to=valid_to,
                    is_current=valid_to is None,
                )
            )
            await session.commit()
            created += 1
            results.append(
                BulkRowResult(row=i, status="created", code=code, error=None)
            )
        except ValueError as exc:
            await session.rollback()
            results.append(
                BulkRowResult(row=i, status="error", code=code or None, error=str(exc))
            )

    # One audit row per import (not per data row): counts in detail.
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=BULK_IMPORT,
        target="facilitators",
        detail={
            "rows": len(rows),
            "created": created,
            "errors": len(rows) - created,
        },
    )
    await session.commit()
    return BulkImportResult(
        created_count=created,
        error_count=len(rows) - created,
        rows=results,
    )


@router.post(
    "/communities/bulk",
    response_model=BulkImportResult,
    status_code=status.HTTP_201_CREATED,
    summary="Bulk import communities from CSV (create-only, per-row results)",
)
async def bulk_communities(
    body: BulkImportRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> BulkImportResult:
    """Create-only (like facilitators): an existing community_code is a row
    error, never an overwrite — communities anchor cohorts and devices, so
    an import must not silently redefine one."""
    rows = _read_rows(body.csv, _COMM_REQUIRED)
    results: list[BulkRowResult] = []
    created = 0

    for i, row in enumerate(rows, start=2):  # header is row 1
        code = row["community_id"]
        try:
            if not code:
                raise ValueError("community_id is empty")
            if not _CODE_RE.fullmatch(code):
                raise ValueError(
                    "community_id must be 3-32 characters: uppercase "
                    "letters, digits or hyphens"
                )
            display_name = row["display_name"]
            if not display_name:
                raise ValueError("display_name is empty")
            dup = await session.scalar(
                select(Community).where(Community.community_code == code)
            )
            if dup is not None:
                raise ValueError(f"community {code!r} already exists")

            active = True  # the model default when the column is absent
            raw_active = row.get("active")
            if raw_active:
                low = raw_active.lower()
                if low in _ACTIVE_TRUE:
                    active = True
                elif low in _ACTIVE_FALSE:
                    active = False
                else:
                    raise ValueError("active must be true or false")

            session.add(
                Community(
                    community_code=code,
                    display_name=display_name,
                    ward=row.get("ward") or None,
                    active=active,
                )
            )
            await session.commit()
            created += 1
            results.append(
                BulkRowResult(row=i, status="created", code=code, error=None)
            )
        except ValueError as exc:
            await session.rollback()
            results.append(
                BulkRowResult(row=i, status="error", code=code or None, error=str(exc))
            )

    # One audit row per import (not per data row): counts in detail.
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=BULK_IMPORT,
        target="communities",
        detail={
            "rows": len(rows),
            "created": created,
            "errors": len(rows) - created,
        },
    )
    await session.commit()
    return BulkImportResult(
        created_count=created,
        error_count=len(rows) - created,
        rows=results,
    )


@router.post(
    "/participants/bulk",
    response_model=BulkImportResult,
    status_code=status.HTTP_201_CREATED,
    summary="Bulk import participants from CSV (per-row results; pin column rejected)",
)
async def bulk_participants(
    body: BulkImportRequest,
    session: AsyncSession = Depends(get_session),
    principal: Principal = _admin_write,
) -> BulkImportResult:
    # Privacy guard first: PINs are never imported (§04).
    header_line = body.csv.strip().splitlines()[0].lower()
    if "pin" in [h.strip() for h in header_line.split(",")]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A 'pin' column is prohibited — credentials are provisioned "
            "separately, never imported (§04)",
        )

    rows = _read_rows(body.csv, _PART_REQUIRED)
    settings = get_settings()
    results: list[BulkRowResult] = []
    created = 0
    updated = 0

    for i, row in enumerate(rows, start=2):
        code = row["participant_code"]
        try:
            if not code:
                raise ValueError("participant_code is empty")
            community = await session.scalar(
                select(Community).where(
                    (Community.community_code == row["community"])
                    | (Community.display_name == row["community"])
                )
            )
            if community is None:
                raise ValueError(f"community {row['community']!r} not found")
            cohort = await session.scalar(
                select(Cohort).where(Cohort.group_code == row["group"])
            )
            if cohort is None:
                raise ValueError(f"group {row['group']!r} not found")
            if cohort.community_id != community.id:
                raise ValueError(
                    f"group {row['group']!r} does not belong to "
                    f"community {row['community']!r}"
                )
            if row["audience"] != cohort.audience:
                raise ValueError(
                    f"audience {row['audience']!r} does not match the "
                    f"cohort audience {cohort.audience!r}"
                )
            if row["status"] not in {"active", "inactive"}:
                raise ValueError("status must be active or inactive")
            msisdn_hash = None
            phone = row.get("ivr_phone") or None
            if phone:
                digits = "".join(ch for ch in phone if ch.isdigit())
                msisdn_hash = hashlib.sha256(
                    f"{settings.msisdn_hash_salt}:{digits}".encode()
                ).hexdigest()

            # Upsert by participant_code (§04 upsert key): re-importing
            # the same file updates in place — zero duplicates created.
            existing = await session.scalar(
                select(Participant).where(Participant.participant_code == code)
            )
            # Optional master-roster name (PRV-02): server-side only; the
            # manifest and the WFP/M&E exports never read it.
            roster_name = (
                row.get("display_name") or row.get("full_name") or None
            )
            if existing is not None:
                existing.cohort_id = cohort.id
                existing.preferred_language = row["language"] or "samburu"
                existing.active = row["status"] == "active"
                if roster_name is not None:
                    existing.display_name = roster_name
                if msisdn_hash is not None:
                    existing.msisdn_hash = msisdn_hash
                if row.get("internal_reference"):
                    existing.internal_reference = row["internal_reference"]
                # ivr_opt_in NEVER touched by an import (consent is separate)
                await session.commit()
                updated += 1
                results.append(
                    BulkRowResult(row=i, status="updated", code=code, error=None)
                )
                continue

            session.add(
                Participant(
                    participant_code=code,
                    cohort_id=cohort.id,
                    display_name=roster_name,
                    preferred_language=row["language"] or "samburu",
                    active=row["status"] == "active",
                    ivr_opt_in=False,  # consent is recorded separately (§04)
                    msisdn_hash=msisdn_hash,
                    internal_reference=row.get("internal_reference") or None,
                )
            )
            await session.commit()
            created += 1
            results.append(
                BulkRowResult(row=i, status="created", code=code, error=None)
            )
        except ValueError as exc:
            await session.rollback()
            results.append(
                BulkRowResult(row=i, status="error", code=code or None, error=str(exc))
            )

    # One audit row per import (not per data row): counts in detail.
    await record(
        session,
        actor_email=principal.subject,
        actor_role=principal.role,
        action=BULK_IMPORT,
        target="participants",
        detail={
            "rows": len(rows),
            "created": created,
            "updated": updated,
            "errors": len(rows) - created - updated,
        },
    )
    await session.commit()
    return BulkImportResult(
        created_count=created + updated,
        error_count=len(rows) - created - updated,
        rows=results,
    )
