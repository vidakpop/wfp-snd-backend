"""Async SQLAlchemy 2.0 ORM models.

Server-side schema mirrors the tablet ingest domain. synced_entities is the
idempotent landing zone: every tablet row lands verbatim keyed by entity_uuid;
typed projection tables for reporting (sessions, media, interactions...) are
normalised views filled in Phase 1B via the same additive pipeline.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON

JSONVariant = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32))  # ADMIN | ME_READONLY
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class TabletDevice(Base):
    __tablename__ = "tablet_devices"

    tablet_device_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    device_profile: Mapped[str] = mapped_column(String(16))  # FACILITATOR | HOUSEHOLD
    group_cohort_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    apk_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    active_package_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    provisioned_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_seen_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ContentPackage(Base):
    __tablename__ = "content_packages"

    package_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    audience_track: Mapped[str] = mapped_column(String(16))  # MIL | HUSBAND | PBW
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    bundle_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_status: Mapped[str] = mapped_column(String(32), default="draft_placeholder")
    publishable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class SyncedEntity(Base):
    """Idempotent landing table: INSERT ... ON CONFLICT (entity_uuid) DO NOTHING."""

    __tablename__ = "synced_entities"

    entity_uuid: Mapped[str] = mapped_column(String(36), primary_key=True)
    entity_table: Mapped[str] = mapped_column(String(64), index=True)
    tablet_device_id: Mapped[str] = mapped_column(String(32), index=True)
    payload: Mapped[dict] = mapped_column(JSONVariant)
    # Clock reconciliation (raw payload timestamps are never modified)
    server_verified_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    clock_trust_status: Mapped[str] = mapped_column(String(32), default="TRUSTED")
    received_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class SyncBatchRecord(Base):
    __tablename__ = "sync_batches"
    __table_args__ = (UniqueConstraint("sync_batch_uuid", "tablet_device_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    sync_batch_uuid: Mapped[str] = mapped_column(String(36), index=True)
    tablet_device_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tablet_devices.tablet_device_id")
    )
    transport_method: Mapped[str] = mapped_column(String(16))
    initiated_at_local: Mapped[str] = mapped_column(String(64))
    # BIGINT: the wall-clock fallback sends epoch-ms (13 digits) until the
    # native SystemClock module lands — int32 overflows and 500s the batch.
    monotonic_ms: Mapped[int] = mapped_column(BigInteger)
    boot_sequence_id: Mapped[int] = mapped_column(Integer)
    app_version: Mapped[str] = mapped_column(String(32))
    contract_version: Mapped[str] = mapped_column(String(16))
    content_version: Mapped[str] = mapped_column(String(64))
    server_received_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    clock_skew_offset_sec: Mapped[int] = mapped_column(Integer, default=0)
    rows_sent: Mapped[int] = mapped_column(Integer, default=0)
    rows_accepted: Mapped[int] = mapped_column(Integer, default=0)
    rows_deduped: Mapped[int] = mapped_column(Integer, default=0)
    rows_rejected: Mapped[int] = mapped_column(Integer, default=0)
    payload_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    http_status: Mapped[str] = mapped_column(Integer, default=200)
