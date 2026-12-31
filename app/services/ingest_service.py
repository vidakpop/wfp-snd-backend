"""Transactional idempotent batch ingest (spec section 7.3 / 9.1).

Guarantees:
- Duplicate uploads (flaky 3G mid-sync retry, USB + Wi-Fi double upload) insert
  ZERO duplicate rows: every row keys on entity_uuid with ON CONFLICT DO NOTHING
  on PostgreSQL (IntegrityError fallback keeps tests portable on SQLite).
- The whole batch is one transaction: either every new row lands or none does.
- clock_skew_offset_sec is stamped on the batch; per-record reconciliation
  metadata (server_verified_utc + clock_trust_status) is stored WITHOUT ever
  modifying the raw payload's timestamp_local.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock_reconcile import (
    TRUSTED,
    compute_clock_skew,
    needs_reconciliation,
    verify_record_time,
)
from app.core.security import sign_ack_token
from app.models import SyncBatchRecord, SyncedEntity
from app.schemas.sync import SyncAckResponse, SyncBatch
from app.services.delivery_projection import PROJECTED_ENTITIES


def _ordering(payload: dict) -> tuple[int, int] | None:
    """The tablet-side write order: (boot_sequence_id, monotonic_ms).

    monotonic_ms alone is NOT enough — it resets on reboot, so cross-boot
    snapshots order by boot first, then monotonic time within the boot.
    Payloads without both fields return None (no ordering information).
    """
    boot = payload.get("boot_sequence_id")
    mono = payload.get("monotonic_ms")
    if isinstance(boot, int) and isinstance(mono, int):
        return (boot, mono)
    return None


def _is_stale_snapshot(stored: dict, incoming: dict) -> bool:
    """True when the incoming snapshot is strictly OLDER than the stored one.

    An in-flight batch can deliver a stale snapshot AFTER a newer cycle
    already landed the same entity (reordered cycles over a flaky link).
    Latest CONTENT wins — a strictly older (boot, monotonic) pair is skipped.
    Equal pairs are identical snapshots (idempotent re-delivery: not stale).
    """
    a = _ordering(stored)
    b = _ordering(incoming)
    if a is None or b is None:
        return False  # no ordering info: keep arrival-wins behaviour
    return b < a


class IngestService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def ingest(self, batch: SyncBatch, *, payload_sha256: str | None) -> SyncAckResponse:
        server_received_at_utc = datetime.now(UTC)
        header = batch.header

        # Batch-level clock skew (never overwrites anything client-side)
        skew = compute_clock_skew(server_received_at_utc, header.initiated_at_local)
        reconcile_needed = needs_reconciliation(skew, header.initiated_at_local)

        accepted = 0
        deduped = 0
        rejected = 0

        for row in batch.rows:
            verified_utc, trust_status = self._reconcile_row(
                row.payload, header, server_received_at_utc, reconcile_needed
            )
            outcome = await self._insert_row(
                row.entity_uuid,
                row.entity_table,
                header.tablet_device_id,
                row.payload,
                verified_utc,
                trust_status,
            )
            if outcome == "inserted":
                accepted += 1
            else:
                deduped += 1
            if outcome in ("inserted", "updated"):
                await self._project_row(
                    row.entity_table,
                    row.entity_uuid,
                    header.tablet_device_id,
                    row.payload,
                    verified_utc,
                    trust_status,
                )

        await self._record_batch(
            batch,
            server_received_at_utc=server_received_at_utc,
            clock_skew_offset_sec=skew,
            rows_sent=len(batch.rows),
            rows_accepted=accepted,
            rows_deduped=deduped,
            rows_rejected=rejected,
            payload_sha256=payload_sha256,
        )
        await self.db.commit()

        ack_token = sign_ack_token(
            batch_uuid=header.sync_batch_uuid,
            received_at_utc=server_received_at_utc,
            accepted=accepted,
            deduped=deduped,
        )
        return SyncAckResponse(
            batch_uuid=header.sync_batch_uuid,
            server_received_at_utc=server_received_at_utc,
            clock_skew_offset_sec=skew,
            accepted=accepted,
            deduped=deduped,
            rejected=rejected,
            ack_token=ack_token,
        )

    # ------------------------------------------------------------------ rows
    def _reconcile_row(
        self,
        payload: dict,
        header,
        server_received_at_utc: datetime,
        reconcile_needed: bool,
    ) -> tuple[datetime | None, str]:
        monotonic = payload.get("monotonic_ms")
        boot_id = payload.get("boot_sequence_id")
        if not reconcile_needed or monotonic is None or boot_id is None:
            return None, TRUSTED
        verified = verify_record_time(
            record_monotonic_ms=int(monotonic),
            record_boot_sequence_id=int(boot_id),
            batch_monotonic_ms=header.monotonic_ms,
            batch_boot_sequence_id=header.boot_sequence_id,
            server_received_at_utc=server_received_at_utc,
        )
        return verified.server_verified_utc, verified.clock_trust_status

    async def _insert_row(
        self,
        entity_uuid: str,
        entity_table: str,
        tablet_device_id: str,
        payload: dict,
        verified_utc: datetime | None,
        trust_status: str,
    ) -> str:
        """Outcome: "inserted" | "updated" | "stale".

        "stale" is a strictly-older snapshot that must not overwrite the
        stored one; "updated" is a newer snapshot that landed. Both count
        as deduped in the ack — the typed projection runs for inserted
        and updated rows only, so it can never regress a session or an
        attendance record to an older state.

        A field tablet is the single writer of its own entities, so a resent
        entity_uuid normally carries a NEWER snapshot (attendance updated with
        an IVR link, a session advancing blocks, guest counts). First-wins
        dedupe here froze every entity at its first sync - the reporting
        layer never saw any later state. Duplicate delivery of an IDENTICAL
        batch is still a no-op update, so A08's zero-duplicate guarantee
        holds: one row per entity_uuid, latest snapshot wins.

        "Latest" is the latest CONTENT, not latest ARRIVAL: an in-flight
        batch can deliver a stale snapshot AFTER a newer cycle already
        landed it (reordered cycles over a flaky link). Payloads carry
        (boot_sequence_id, monotonic_ms) — an incoming snapshot that is
        strictly OLDER than the stored one is skipped (counted as deduped;
        the ack stays idempotent). Payloads without ordering fields keep
        the arrival-wins behaviour.
        """
        if self.db.bind is not None and self.db.bind.dialect.name == "postgresql":
            # Accepted-vs-deduped accounting needs to know whether the row is
            # new; ON CONFLICT DO UPDATE returns a nonzero rowcount for
            # updates too, so a duplicate batch would count as accepted.
            # Check first, then write; the DO UPDATE branch keeps the write
            # itself race-safe (a concurrent insert of the same uuid lands
            # as an update, so the one-row-per-entity guarantee holds).
            existing = await self.db.get(SyncedEntity, entity_uuid)
            if existing is None:
                stmt = pg_insert(SyncedEntity).values(
                    entity_uuid=entity_uuid,
                    entity_table=entity_table,
                    tablet_device_id=tablet_device_id,
                    payload=payload,
                    server_verified_utc=verified_utc,
                    clock_trust_status=trust_status,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["entity_uuid"],
                    set_={
                        "payload": stmt.excluded.payload,
                        "server_verified_utc": stmt.excluded.server_verified_utc,
                        "clock_trust_status": stmt.excluded.clock_trust_status,
                    },
                )
                await self.db.execute(stmt)
                return "inserted"
            if _is_stale_snapshot(existing.payload, payload):
                return "stale"
            stmt = update(SyncedEntity).where(
                SyncedEntity.entity_uuid == entity_uuid
            ).values(
                payload=payload,
                server_verified_utc=verified_utc,
                clock_trust_status=trust_status,
            )
            await self.db.execute(stmt)
            return "updated"
        # Portable path (SQLite tests / dev): aiosqlite savepoints are unreliable
        # after a failed insert (pysqlite quirk), so upsert explicitly.
        # The production guarantee lives on the PostgreSQL ON CONFLICT branch.
        existing = await self.db.get(SyncedEntity, entity_uuid)
        if existing is not None:
            if _is_stale_snapshot(existing.payload, payload):
                return "stale"
            existing.payload = payload
            existing.server_verified_utc = verified_utc
            existing.clock_trust_status = trust_status
            await self.db.flush()
            return "updated"
        self.db.add(
            SyncedEntity(
                entity_uuid=entity_uuid,
                entity_table=entity_table,
                tablet_device_id=tablet_device_id,
                payload=payload,
                server_verified_utc=verified_utc,
                clock_trust_status=trust_status,
            )
        )
        await self.db.flush()
        return "inserted"

    async def _project_row(
        self,
        entity_table: str,
        entity_uuid: str,
        tablet_device_id: str,
        payload: dict,
        verified_utc: datetime | None,
        trust_status: str,
    ) -> None:
        """Typed delivery projection (Phase 1B): sessions and
        attendance_records land normalised in the SAME transaction, so
        the admin read side never races the landing zone. Unknown entity
        tables stay in synced_entities only (media, interactions...
        project when their reporting surfaces land)."""
        projector = PROJECTED_ENTITIES.get(entity_table)
        if projector is None:
            return
        await projector(
            self.db,
            entity_uuid,
            tablet_device_id,
            payload,
            verified_utc,
            trust_status,
        )

    async def _record_batch(
        self,
        batch: SyncBatch,
        *,
        server_received_at_utc: datetime,
        clock_skew_offset_sec: int,
        rows_sent: int,
        rows_accepted: int,
        rows_deduped: int,
        rows_rejected: int,
        payload_sha256: str | None,
    ) -> None:
        """One receipt row per (batch_uuid, tablet): a re-uploaded batch keeps
        its original receipt; the ACK response still carries the fresh
        accepted/deduped counts for THIS upload attempt."""
        header = batch.header
        existing = await self.db.scalar(
            select(SyncBatchRecord).where(
                SyncBatchRecord.sync_batch_uuid == header.sync_batch_uuid,
                SyncBatchRecord.tablet_device_id == header.tablet_device_id,
            )
        )
        if existing is not None:
            return  # receipt already recorded on an earlier upload attempt
        self.db.add(
            SyncBatchRecord(
                sync_batch_uuid=header.sync_batch_uuid,
                tablet_device_id=header.tablet_device_id,
                transport_method=header.transport_method,
                initiated_at_local=header.initiated_at_local.isoformat(),
                monotonic_ms=header.monotonic_ms,
                boot_sequence_id=header.boot_sequence_id,
                app_version=header.app_version,
                contract_version=header.contract_version,
                content_version=header.content_version,
                server_received_at_utc=server_received_at_utc,
                clock_skew_offset_sec=clock_skew_offset_sec,
                rows_sent=rows_sent,
                rows_accepted=rows_accepted,
                rows_deduped=rows_deduped,
                rows_rejected=rows_rejected,
                payload_sha256=payload_sha256,
                http_status=200,
            )
        )
        await self.db.flush()


def verify_payload_sha256(raw_body: bytes, claimed_sha256: str | None) -> bool:
    """Constant-time compare of the X-Payload-SHA256 header against the raw body."""
    if not claimed_sha256:
        return True  # header optional; gzip+TLS provide integrity in transit
    actual = hashlib.sha256(raw_body).hexdigest()
    return hmac.compare_digest(actual, claimed_sha256.lower())
