"""One-off backfill: project existing synced_entities into the typed tables.

Run once after migration 0015 on each environment that already carries
synced batches (Neon prod, VPS staging):

    python -m app.tools.backfill_delivery

Idempotent: rows are upserted keyed by entity_uuid, replayed in received
order so the latest stored snapshot lands last — the projection ends in
the same state an online ingest would have produced.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import build_async_engine, get_settings
from app.models import AttendanceRecord, SessionRecord, SyncedEntity
from app.services.delivery_projection import attendance_fields, session_fields


async def _backfill(db: AsyncSession) -> dict[str, int]:
    counts = {"sessions": 0, "attendance_records": 0, "skipped": 0}
    rows = (
        await db.scalars(
            select(SyncedEntity)
            .where(
                SyncedEntity.entity_table.in_(["sessions", "attendance_records"])
            )
            .order_by(SyncedEntity.received_at_utc, SyncedEntity.entity_uuid)
        )
    ).all()
    for row in rows:
        payload = row.payload if isinstance(row.payload, dict) else {}
        if row.entity_table == "sessions":
            values = session_fields(payload)
            existing = await db.get(SessionRecord, row.entity_uuid)
            if existing is None:
                db.add(
                    SessionRecord(
                        session_uuid=row.entity_uuid,
                        tablet_device_id=row.tablet_device_id,
                        clock_trust_status=row.clock_trust_status,
                        server_verified_utc=row.server_verified_utc,
                        projected_at_utc=datetime.now(UTC),
                        **values,
                    )
                )
            else:
                for column, value in values.items():
                    setattr(existing, column, value)
                existing.tablet_device_id = row.tablet_device_id
                existing.clock_trust_status = row.clock_trust_status
                existing.server_verified_utc = row.server_verified_utc
                existing.projected_at_utc = datetime.now(UTC)
            counts["sessions"] += 1
        elif row.entity_table == "attendance_records":
            values = attendance_fields(payload)
            existing = await db.get(AttendanceRecord, row.entity_uuid)
            if existing is None:
                db.add(
                    AttendanceRecord(
                        attendance_uuid=row.entity_uuid,
                        tablet_device_id=row.tablet_device_id,
                        clock_trust_status=row.clock_trust_status,
                        server_verified_utc=row.server_verified_utc,
                        projected_at_utc=datetime.now(UTC),
                        **values,
                    )
                )
            else:
                for column, value in values.items():
                    setattr(existing, column, value)
                existing.tablet_device_id = row.tablet_device_id
                existing.clock_trust_status = row.clock_trust_status
                existing.server_verified_utc = row.server_verified_utc
                existing.projected_at_utc = datetime.now(UTC)
            counts["attendance_records"] += 1
        else:
            counts["skipped"] += 1
    await db.commit()
    return counts


async def main() -> None:
    engine = build_async_engine(get_settings().async_database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            counts = await _backfill(db)
    finally:
        await engine.dispose()
    print(
        "backfill complete:",
        f"{counts['sessions']} sessions,",
        f"{counts['attendance_records']} attendance rows,",
        f"{counts['skipped']} skipped",
    )


if __name__ == "__main__":
    asyncio.run(main())
