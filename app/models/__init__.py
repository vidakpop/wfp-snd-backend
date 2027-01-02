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
    Float,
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
    # MFA (TOTP), required per admin brief §14 before production use.
    mfa_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    mfa_enrolled_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Login hardening (rate-limit/lockout state persisted server-side).
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Staff lifecycle (admin-managed): suspended staff cannot log in.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Community(Base):
    """Admin brief §03, stable community_id independent of readable names."""

    __tablename__ = "communities"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    community_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120))
    county: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subcounty: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ward: Mapped[str | None] = mapped_column(String(64), nullable=True)
    default_language: Mapped[str] = mapped_column(String(16), default="samburu")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Cohort(Base):
    """Group/cohort: every user, device, session and report traces to this."""

    __tablename__ = "cohorts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    group_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    community_id: Mapped[str] = mapped_column(String(36), ForeignKey("communities.id"))
    audience: Mapped[str] = mapped_column(String(16))  # MIL | HUSBAND | PBW
    cohort_name: Mapped[str] = mapped_column(String(120))
    start_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    target_module: Mapped[str | None] = mapped_column(String(32), nullable=True)
    meeting_schedule: Mapped[str | None] = mapped_column(String(120), nullable=True)
    roster_size: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Facilitator(Base):
    __tablename__ = "facilitators"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    facilitator_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    languages: Mapped[str] = mapped_column(String(120), default="samburu")  # csv
    status: Mapped[str] = mapped_column(String(32), default="active")  # active | on_leave
    device_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("tablet_devices.tablet_device_id"), nullable=True
    )
    login_provisioning: Mapped[str] = mapped_column(String(32), default="tablet_only")
    # Numeric code the facilitator types on the tablet's digit keypad
    # (walkthrough 03). NULL = not provisioned; that facilitator cannot
    # log in on a tablet until the admin sets one.
    login_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    staff_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class FacilitatorAssignment(Base):
    """Assignment history, replacement/transfer preserved (§03)."""

    __tablename__ = "facilitator_assignments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    facilitator_id: Mapped[str] = mapped_column(String(36), ForeignKey("facilitators.id"))
    cohort_id: Mapped[str] = mapped_column(String(36), ForeignKey("cohorts.id"))
    valid_from: Mapped[str] = mapped_column(String(16))
    valid_to: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)


class Participant(Base):
    """Coded participants, opaque codes on the tablet; the RESTRICTED
    master-roster name lives server-side only (PRV-02: names never sync
    to devices, never enter the WFP/M&E exports, never appear in audit
    details, the roster manifest keeps deriving display_label from the
    code)."""

    __tablename__ = "participants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    participant_code: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    cohort_id: Mapped[str] = mapped_column(String(36), ForeignKey("cohorts.id"))
    # Master-roster field (admin §04/PRV-02): nullable, coded-only rows
    # stay valid; the call-out roster export is the only name-bearing
    # artifact and is flagged for WFP/SND sign-off.
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    preferred_language: Mapped[str] = mapped_column(String(16), default="samburu")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # IVR consent is separate from registration/PIN (§04): consent only,
    # phone stored as salted hash, never raw.
    ivr_opt_in: Mapped[bool] = mapped_column(Boolean, default=False)
    ivr_consent_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    msisdn_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    internal_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # OPTIONAL register PIN (walkthrough 04): NULL = not provisioned; the
    # tablet register hides the PIN affordance for that participant.
    pin_display: Mapped[str | None] = mapped_column(String(12), nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AlertRecord(Base):
    """Admin brief §13 operational alerts."""

    __tablename__ = "alert_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    alert_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    severity: Mapped[str] = mapped_column(String(16))  # warning | critical
    alert_type: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200))
    affected_kind: Mapped[str] = mapped_column(String(24))
    # device | group | community | module | ivr | data_quality
    affected_ref: Mapped[str] = mapped_column(String(48))
    recommended_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="open")
    # open | acknowledged | resolved
    owner: Mapped[str | None] = mapped_column(String(64), nullable=True)
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    first_occurred_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    latest_occurred_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)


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
    # Admin registry facts (§03 device entity + §08 sync health).
    asset_tag: Mapped[str | None] = mapped_column(String(32), nullable=True)
    community_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("communities.id"), nullable=True
    )
    custodian_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    roster_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_sync_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_queue_rows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    battery_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)
    storage_free_gb: Mapped[int | None] = mapped_column(Integer, nullable=True)


class DeviceEnrolment(Base):
    """One installation of the app asking to join the programme's tablets."""

    __tablename__ = "device_enrolments"

    install_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    secret_sha256: Mapped[str] = mapped_column(String(64))
    code: Mapped[str] = mapped_column(String(8))
    # pending | approved | rejected | replaced (its id moved to another install)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    hardware_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    manufacturer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    os_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    apk_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    claimed_device_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tablet_device_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("tablet_devices.tablet_device_id"), nullable=True, index=True
    )
    requested_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_contact_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    decided_at_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decided_by: Mapped[str | None] = mapped_column(String(255), nullable=True)


class AlertEvent(Base):
    """Audit trail for alert lifecycle actions (§13 incident history)."""

    __tablename__ = "alert_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    alert_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("alert_records.id"), index=True
    )
    action: Mapped[str] = mapped_column(String(24))  # acknowledged | resolved
    actor_email: Mapped[str] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ContentPackage(Base):
    __tablename__ = "content_packages"

    package_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    audience_track: Mapped[str] = mapped_column(String(16))  # MIL | HUSBAND | PBW
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    # Frozen canonical manifest snapshot (0012), packages/latest serves
    # exactly what was published, never a recomputation from live state.
    manifest_json: Mapped[str] = mapped_column(Text, default="{}")
    bundle_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_status: Mapped[str] = mapped_column(String(32), default="draft_placeholder")
    publishable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Module(Base):
    """Curriculum module registry, admin-controlled, seeded from the approved
    master curriculum spec (audience tracks MIL / HUSBAND / PBW). Publishable
    stays False until programme sign-off; MIL06 carries a hard clinical gate
    enforced in the API layer, never just in data."""

    __tablename__ = "modules"
    __table_args__ = (UniqueConstraint("audience_track", "module_order"),)

    module_code: Mapped[str] = mapped_column(String(16), primary_key=True)
    audience_track: Mapped[str] = mapped_column(String(16))  # MIL | HUSBAND | PBW
    title: Mapped[str] = mapped_column(String(200))
    module_order: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), default="draft")
    # draft | review | published | retired
    publishable: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class ModuleAsset(Base):
    """Uploaded media asset attached to a module, per language. file_uri must
    reference an already-uploaded file, the registry never fabricates media."""

    __tablename__ = "module_assets"
    __table_args__ = (UniqueConstraint("module_code", "asset_key", "language"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    module_code: Mapped[str] = mapped_column(String(16), ForeignKey("modules.module_code"))
    asset_key: Mapped[str] = mapped_column(String(64))  # welcome_audio, story_video_p1...
    asset_type: Mapped[str] = mapped_column(String(16))  # audio | video | image
    language: Mapped[str] = mapped_column(String(16))  # samburu | sw
    file_uri: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    duration_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer)
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class ModuleGame(Base):
    """Game activity mapped to a curriculum module, the admin-controlled
    one-to-one link between the session flow and the reusable game
    templates G01-G05. The deck is authored here (cards with per-language
    asset references); the tablet packager turns these rows into engine
    manifests. One game template per module slot (UNIQUE module+game)."""

    __tablename__ = "module_games"
    __table_args__ = (UniqueConstraint("module_code", "game_code"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    module_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("modules.module_code")
    )
    game_code: Mapped[str] = mapped_column(String(4))  # G01..G05
    deck: Mapped[dict] = mapped_column(JSONVariant)  # cards + categories + refs
    order_in_module: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class ModuleScreen(Base):
    """One block of a module's session flow, the tablet's screen
    sequence, admin-visible. Slots declare what each block consumes
    (audio/video/game deck) with the canonical asset_key an upload
    should carry; coverage is computed live against module_assets.
    Seeded from the approved manifest structure (the mobile contract),
    never hand-invented."""

    __tablename__ = "module_screens"
    __table_args__ = (UniqueConstraint("module_code", "block_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    module_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("modules.module_code")
    )
    block_id: Mapped[str] = mapped_column(String(16))
    block_order: Mapped[int] = mapped_column(Integer)
    block_type: Mapped[str] = mapped_column(String(32))
    label_en: Mapped[str] = mapped_column(String(120))
    slots: Mapped[list] = mapped_column(JSONVariant)  # [{field,type,required,label,expected_key}]
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class Language(Base):
    """Governed narration-language catalogue, admin-controlled, seeded with
    the programme's approved languages. Assets count against a language;
    the catalogue is the single source of which languages exist, not the
    asset table. A language is retired, not deleted, once assets reference
    it (the API refuses the delete and names the blocker)."""

    __tablename__ = "languages"

    code: Mapped[str] = mapped_column(String(16), primary_key=True)  # samburu | sw | ...
    label: Mapped[str] = mapped_column(String(64))  # "Samburu", "Swahili"
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | retired
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class SupportContact(Base):
    """Offline help directory entry, the official service numbers the
    tablet surfaces for help and referrals (CHP, clinic, safeguarding,
    SND office). These are institutional contacts, not participant PII:
    the phone is stored in full because the tablet's help affordance
    dials it. Scoped programme-wide or to one community."""

    __tablename__ = "support_contacts"

    contact_id: Mapped[str] = mapped_column(String(16), primary_key=True)  # SUP-001
    role: Mapped[str] = mapped_column(String(120))  # "Community Health Promoter - Maralal"
    scope_type: Mapped[str] = mapped_column(String(16))  # global | community
    community_code: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("communities.community_code"), nullable=True
    )
    phone: Mapped[str] = mapped_column(String(32))  # full MSISDN - the tablet dials it
    escalation_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    languages: Mapped[str] = mapped_column(String(120), default="samburu")  # csv: samburu,sw
    operating_hours: Mapped[str] = mapped_column(String(120), default="")
    active_from: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ISO date
    active_to: Mapped[str | None] = mapped_column(String(10), nullable=True)
    display_priority: Mapped[int] = mapped_column(Integer, default=100)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | inactive
    created_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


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
    # native SystemClock module lands, int32 overflows and 500s the batch.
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


class SessionRecord(Base):
    """Typed projection of the tablet `sessions` wire rows (Phase 1B).

    synced_entities keeps every row verbatim; this is the normalised view
    the admin console reads (group page, facilitator record, analytics).
    Keyed by the wire entity_uuid (= session_uuid); single-writer latest
    snapshot wins, exactly like synced_entities. Columns mirror the
    tablet schema; unknown/absent fields project to NULL, the projection
    is tolerant, the ingest is the validator.
    """

    __tablename__ = "session_records"

    session_uuid: Mapped[str] = mapped_column(String(64), primary_key=True)
    tablet_device_id: Mapped[str | None] = mapped_column(String(32), index=True)
    device_profile: Mapped[str | None] = mapped_column(String(32))
    delivery_mode: Mapped[str | None] = mapped_column(String(32))
    audience_track: Mapped[str | None] = mapped_column(String(16), index=True)
    module_id: Mapped[str | None] = mapped_column(String(64))
    content_version: Mapped[str | None] = mapped_column(String(64))
    facilitator_code: Mapped[str | None] = mapped_column(String(32), index=True)
    group_cohort_id: Mapped[str | None] = mapped_column(String(32), index=True)
    participant_user_id: Mapped[int | None] = mapped_column(Integer)
    attendees_registered_count: Mapped[int | None] = mapped_column(Integer)
    attendees_guest_count: Mapped[int | None] = mapped_column(Integer)
    session_date_local: Mapped[str | None] = mapped_column(String(16))
    started_at_local: Mapped[str | None] = mapped_column(String(40))
    ended_at_local: Mapped[str | None] = mapped_column(String(40))
    active_duration_sec: Mapped[int | None] = mapped_column(Integer)
    paused_duration_sec: Mapped[int | None] = mapped_column(Integer)
    start_monotonic_ms: Mapped[int | None] = mapped_column(BigInteger)
    boot_sequence_id: Mapped[int | None] = mapped_column(Integer)
    completion_status: Mapped[str | None] = mapped_column(String(16), index=True)
    recap_video_completed: Mapped[bool | None] = mapped_column(Boolean)
    support_requested: Mapped[bool | None] = mapped_column(Boolean)
    quiz_score_pct: Mapped[float | None] = mapped_column(Float)
    # Ingest reconciliation metadata (mirrors synced_entities).
    clock_trust_status: Mapped[str | None] = mapped_column(String(32))
    server_verified_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    projected_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class AttendanceRecord(Base):
    """Typed projection of the tablet `attendance_records` wire rows.

    One row per (session, participant), the register roll-call truth the
    group page and participant history read. `present` is the register
    checkbox; IVR linkage carries only the masked mobile + consent flag
    (the raw local digits are stripped on the tablet before sync).
    """

    __tablename__ = "attendance_records"

    attendance_uuid: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_uuid: Mapped[str] = mapped_column(String(64), index=True)
    tablet_device_id: Mapped[str | None] = mapped_column(String(32), index=True)
    group_cohort_id: Mapped[str | None] = mapped_column(String(32), index=True)
    participant_code: Mapped[str | None] = mapped_column(String(48), index=True)
    display_label: Mapped[str | None] = mapped_column(String(120))
    present: Mapped[bool | None] = mapped_column(Boolean)
    pin_display: Mapped[str | None] = mapped_column(String(12))
    ivr_linked: Mapped[bool | None] = mapped_column(Boolean)
    ivr_mobile_masked: Mapped[str | None] = mapped_column(String(32))
    ivr_link_consent: Mapped[bool | None] = mapped_column(Boolean)
    recorded_at_local: Mapped[str | None] = mapped_column(String(40))
    monotonic_ms: Mapped[int | None] = mapped_column(BigInteger)
    boot_sequence_id: Mapped[int | None] = mapped_column(Integer)
    clock_trust_status: Mapped[str | None] = mapped_column(String(32))
    server_verified_utc: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    projected_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow
    )


class AuditLog(Base):
    """Platform audit trail, one row per security-relevant admin action.

    Append-only: rows are written once and never updated or deleted; the
    /admin/audit reader and the M&E export are the only consumers. detail
    carries structured context (counts, field names, reasons), never
    credentials or participant PII (§04).
    """

    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    occurred_at_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, index=True
    )
    actor_email: Mapped[str] = mapped_column(String(255))
    actor_role: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSONVariant, nullable=True)
