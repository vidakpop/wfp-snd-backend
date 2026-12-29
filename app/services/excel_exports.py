"""Excel export engine — real workbooks from the live database.

Two formats (admin brief §12):
- Simplified 2-Tab WFP Participant Metrics workbook (Diana & Dipanshi):
  a non-technical monthly summary tab + the coded participant log.
- Full multi-tab M&E workbook: every roster/fleet/alert table with an
  as-of header.

Privacy (§04/KDPA): participants appear as opaque codes only — never
names or phone numbers; IVR linkage is consent status only. Learning-
activity columns (module access, quiz scores, time spent) arrive with
the analytics release — the summary tab states this once instead of
fabricating empty metric columns.
"""
from __future__ import annotations

import io
from datetime import UTC, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AlertEvent,
    AlertRecord,
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    TabletDevice,
)

HEADER_FILL = PatternFill("solid", fgColor="0F6B5C")
HEADER_FONT = Font(color="FFFFFF", bold=True)
TITLE_FONT = Font(bold=True, size=13)
NOTE_FONT = Font(italic=True, color="6B7280")


def _utcnow_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _sheet(wb: Workbook, title: str) -> object:
    ws = wb.create_sheet(title)
    ws.freeze_panes = "A3"
    return ws


def _write_table(ws, headers: list[str], rows: list[list[object]]) -> None:
    for col, header in enumerate(headers, start=1):
        cell = ws.cell(row=2, column=col, value=header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    for r, row in enumerate(rows, start=3):
        for c, value in enumerate(row, start=1):
            ws.cell(row=r, column=c, value=value)
    for col, header in enumerate(headers, start=1):
        cells = [len(str(row[col - 1])) for row in rows]
        width = max([len(str(header)), *cells]) if cells else len(str(header))
        ws.column_dimensions[get_column_letter(col)].width = min(max(width + 2, 10), 48)


def _title(ws, title: str, note: str | None = None) -> None:
    ws.cell(row=1, column=1, value=f"{title} · as of {_utcnow_iso()}").font = TITLE_FONT
    if note:
        cell = ws.cell(row=1, column=3, value=note)
        cell.font = NOTE_FONT


async def _current_assignments(session: AsyncSession) -> dict[str, list[str]]:
    by_cohort: dict[str, list[str]] = {}
    rows = (
        await session.execute(
            select(Cohort, Facilitator)
            .join(
                FacilitatorAssignment,
                FacilitatorAssignment.cohort_id == Cohort.id,
            )
            .join(
                Facilitator,
                FacilitatorAssignment.facilitator_id == Facilitator.id,
            )
            .where(FacilitatorAssignment.is_current.is_(True))
            .order_by(Cohort.group_code, Facilitator.facilitator_code)
        )
    ).all()
    for cohort, facilitator in rows:
        by_cohort.setdefault(cohort.group_code, []).append(facilitator.facilitator_code)
    return by_cohort


def build_wfp_simplified(
    summary: dict[str, object],
    participants: list[list[object]],
) -> bytes:
    """Two-tab workbook: monthly summary + coded participant log."""
    wb = Workbook()
    wb.remove(wb.active)

    ws = _sheet(wb, "Monthly summary")
    _title(
        ws,
        "WFP SND — monthly summary",
        "Learning-activity metrics arrive with the analytics release.",
    )
    _write_table(ws, ["Metric", "Value"], [[k, v] for k, v in summary.items()])

    ws = _sheet(wb, "Participant log")
    _title(ws, "Coded participant log", "Codes only — no names or phone numbers.")
    _write_table(
        ws,
        [
            "Participant code",
            "Cohort",
            "Community",
            "Audience",
            "Language",
            "Status",
            "IVR opted in",
            "Registered (UTC)",
        ],
        participants,
    )
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def build_me_comprehensive(
    communities: list[list[object]],
    cohorts: list[list[object]],
    facilitators: list[list[object]],
    participants: list[list[object]],
    devices: list[list[object]],
    alerts: list[list[object]],
    alert_events: list[list[object]],
) -> bytes:
    """Full multi-tab M&E workbook — every operational table."""
    wb = Workbook()
    wb.remove(wb.active)

    ws = _sheet(wb, "Communities")
    _title(ws, "Communities")
    _write_table(
        ws,
        ["Code", "Name", "County", "Subcounty", "Ward", "Language", "Active", "Created (UTC)"],
        communities,
    )

    ws = _sheet(wb, "Cohorts")
    _title(ws, "Cohorts")
    _write_table(
        ws,
        [
            "Group code", "Community", "Audience", "Cohort name",
            "Roster size", "Active", "Start date", "Facilitators",
        ],
        cohorts,
    )

    ws = _sheet(wb, "Facilitators")
    _title(ws, "Facilitator roster")
    _write_table(
        ws,
        ["Code", "Name", "Status", "Languages", "Community", "Tablet", "Current cohorts"],
        facilitators,
    )

    ws = _sheet(wb, "Participants")
    _title(ws, "Coded participants", "Codes only — no names or phone numbers.")
    _write_table(
        ws,
        [
            "Participant code", "Cohort", "Community", "Audience",
            "Language", "Active", "IVR opted in", "Registered (UTC)",
        ],
        participants,
    )

    ws = _sheet(wb, "Devices")
    _title(ws, "Tablet fleet")
    _write_table(
        ws,
        [
            "Device", "Profile", "Community", "Cohort", "Revoked",
            "Last sync (UTC)", "Battery %", "Storage free GB", "Queue rows",
        ],
        devices,
    )

    ws = _sheet(wb, "Alerts")
    _title(ws, "Operational alerts")
    _write_table(
        ws,
        [
            "Alert code", "Severity", "Type", "Title", "Status", "Owner",
            "Occurrences", "First (UTC)", "Latest (UTC)", "Resolution note",
        ],
        alerts,
    )

    ws = _sheet(wb, "Alert events")
    _title(ws, "Alert audit trail")
    _write_table(
        ws,
        ["Alert code", "Action", "Actor", "Note", "At (UTC)"],
        alert_events,
    )

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


async def gather_wfp_simplified_data(session: AsyncSession) -> tuple[dict, list]:
    """Summary metrics + participant log rows from the live database."""
    communities = (await session.scalars(select(Community))).all()
    cohorts = (await session.scalars(select(Cohort))).all()
    participants = (await session.scalars(select(Participant))).all()
    devices = (await session.scalars(select(TabletDevice))).all()
    alerts = (await session.scalars(select(AlertRecord))).all()

    community_by_id = {c.id: c for c in communities}
    cohort_by_id = {c.id: c for c in cohorts}

    summary: dict[str, object] = {
        "Communities (active)": sum(1 for c in communities if c.active),
        "Cohorts (active)": sum(1 for c in cohorts if c.active),
        "Participants (registered)": len(participants),
        "Participants (active)": sum(1 for p in participants if p.active),
        "Participants (IVR opted in)": sum(1 for p in participants if p.ivr_opt_in),
        "Tablets (total)": len(devices),
        "Tablets (revoked)": sum(1 for d in devices if d.revoked),
        "Alerts (open)": sum(1 for a in alerts if a.status == "open"),
        "Alerts (acknowledged)": sum(1 for a in alerts if a.status == "acknowledged"),
        "Alerts (resolved)": sum(1 for a in alerts if a.status == "resolved"),
    }

    rows = []
    for p in sorted(participants, key=lambda x: x.participant_code):
        cohort = cohort_by_id.get(p.cohort_id)
        community = community_by_id.get(cohort.community_id) if cohort else None
        rows.append(
            [
                p.participant_code,
                cohort.group_code if cohort else "—",
                community.community_code if community else "—",
                cohort.audience if cohort else "—",
                p.preferred_language,
                "active" if p.active else "inactive",
                "yes" if p.ivr_opt_in else "no",
                p.created_at_utc.strftime("%Y-%m-%d"),
            ]
        )
    return summary, rows


async def gather_me_comprehensive_data(session: AsyncSession) -> dict[str, list]:
    """Every operational table from the live database."""
    communities = (await session.scalars(select(Community))).all()
    cohorts = (await session.scalars(select(Cohort))).all()
    facilitators = (await session.scalars(select(Facilitator))).all()
    participants = (await session.scalars(select(Participant))).all()
    devices = (await session.scalars(select(TabletDevice))).all()
    alerts = (await session.scalars(select(AlertRecord))).all()
    events = (
        await session.execute(
            select(AlertRecord, AlertEvent)
            .join(AlertEvent, AlertEvent.alert_id == AlertRecord.id)
            .order_by(AlertEvent.created_at_utc)
        )
    ).all()

    community_by_id = {c.id: c for c in communities}
    cohort_by_id = {c.id: c for c in cohorts}
    assignments = await _current_assignments(session)
    fac_cohorts: dict[str, list[str]] = {}
    for group_code, codes in assignments.items():
        for code in codes:
            fac_cohorts.setdefault(code, []).append(group_code)

    comm_rows = [
        [
            c.community_code,
            c.display_name,
            c.county or "—",
            c.subcounty or "—",
            c.ward or "—",
            c.default_language,
            "yes" if c.active else "archived",
            c.created_at_utc.strftime("%Y-%m-%d"),
        ]
        for c in sorted(communities, key=lambda x: x.community_code)
    ]
    cohort_rows = [
        [
            c.group_code,
            community_by_id[c.community_id].community_code,
            c.audience,
            c.cohort_name,
            c.roster_size,
            "yes" if c.active else "no",
            c.start_date or "—",
            ", ".join(assignments.get(c.group_code, [])) or "—",
        ]
        for c in sorted(cohorts, key=lambda x: x.group_code)
    ]
    fac_rows = []
    for f in sorted(facilitators, key=lambda x: x.facilitator_code):
        device = await session.get(TabletDevice, f.device_id) if f.device_id else None
        community = community_by_id.get(device.community_id) if device else None
        fac_rows.append(
            [
                f.facilitator_code,
                f.display_name,
                f.status,
                f.languages,
                community.community_code if community else "—",
                f.device_id or "—",
                ", ".join(fac_cohorts.get(f.facilitator_code, [])) or "—",
            ]
        )
    part_rows = []
    for p in sorted(participants, key=lambda x: x.participant_code):
        cohort = cohort_by_id.get(p.cohort_id)
        community = community_by_id.get(cohort.community_id) if cohort else None
        part_rows.append(
            [
                p.participant_code,
                cohort.group_code if cohort else "—",
                community.community_code if community else "—",
                cohort.audience if cohort else "—",
                p.preferred_language,
                "yes" if p.active else "no",
                "yes" if p.ivr_opt_in else "no",
                p.created_at_utc.strftime("%Y-%m-%d"),
            ]
        )
    device_rows = [
        [
            d.tablet_device_id,
            d.device_profile,
            community_by_id[d.community_id].community_code if d.community_id else "—",
            d.group_cohort_id or "—",
            "yes" if d.revoked else "no",
            d.last_sync_at_utc.strftime("%Y-%m-%d %H:%M") if d.last_sync_at_utc else "never",
            d.battery_pct if d.battery_pct is not None else "—",
            d.storage_free_gb if d.storage_free_gb is not None else "—",
            d.last_queue_rows if d.last_queue_rows is not None else "—",
        ]
        for d in sorted(devices, key=lambda x: x.tablet_device_id)
    ]
    alert_rows = [
        [
            a.alert_code,
            a.severity,
            a.alert_type,
            a.title,
            a.status,
            a.owner or "—",
            a.occurrences,
            a.first_occurred_at_utc.strftime("%Y-%m-%d %H:%M"),
            a.latest_occurred_at_utc.strftime("%Y-%m-%d %H:%M"),
            a.resolution_note or "—",
        ]
        for a in sorted(alerts, key=lambda x: x.alert_code)
    ]
    event_rows = [
        [
            a.alert_code,
            e.action,
            e.actor_email,
            e.note or "—",
            e.created_at_utc.strftime("%Y-%m-%d %H:%M"),
        ]
        for a, e in events
    ]

    return {
        "communities": comm_rows,
        "cohorts": cohort_rows,
        "facilitators": fac_rows,
        "participants": part_rows,
        "devices": device_rows,
        "alerts": alert_rows,
        "alert_events": event_rows,
    }
