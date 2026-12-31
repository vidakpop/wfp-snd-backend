"""Demo reset — wipe programme data and reseed the canonical universe.

Truncates the delivery tables and re-runs seed_programme, keeping the
authored content (modules, module_* assets/screens/games, languages),
content packages, support contacts and the admin user accounts (the
portal login survives a reset).

Programme data wiped:
  communities · cohorts · facilitators · facilitator_assignments ·
  participants · tablet_devices · alert_records · alert_events ·
  synced_entities · sync_batches · session_records · attendance_records ·
  audit_log

Usage:
    .venv/bin/python -m app.tools.reset_demo --yes

The --yes flag is required: without it the tool prints what it would
truncate and exits without touching the database.
"""
from __future__ import annotations

import asyncio
import sys

from sqlalchemy import text

from app.core.db import get_sessionmaker
from app.tools.seed_programme import seed_programme

WIPE_TABLES = [
    "audit_log",
    "attendance_records",
    "session_records",
    "sync_batches",
    "synced_entities",
    "alert_events",
    "alert_records",
    "participants",
    "facilitator_assignments",
    "facilitators",
    "tablet_devices",
    "cohorts",
    "communities",
]


async def _counts(session) -> dict[str, int]:
    return {
        table: int(
            (await session.execute(text(f"SELECT COUNT(*) FROM {table}"))).scalar()
            or 0
        )
        for table in WIPE_TABLES
    }


async def reset_demo() -> dict[str, int]:
    """TRUNCATE + reseed inside one transaction; returns inserted counts."""
    async with get_sessionmaker()() as session:
        before = await _counts(session)
        names = ", ".join(WIPE_TABLES)
        await session.execute(
            text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE")
        )
        inserted = await seed_programme(session)
        after = await _counts(session)
    print("row counts before -> after reset:")
    for table in WIPE_TABLES:
        print(f"  {table:24}: {before[table]:>4} -> {after[table]:>4}")
    return inserted


async def main() -> int:
    if "--yes" not in sys.argv:
        print("Would TRUNCATE:", ", ".join(WIPE_TABLES))
        print("Re-run with --yes to wipe the programme data and reseed.")
        return 1
    inserted = await reset_demo()
    print("seeded:", inserted)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
