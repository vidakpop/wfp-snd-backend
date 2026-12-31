"""Pydantic v2 response schemas for the admin programme read API.

Privacy invariants (admin brief §04):
- Participant payloads expose ONLY code/cohort/language/active/ivr_opt_in/
  consent timestamp — never surrogate ids or msisdn_hash.
- No AdminUser field (password_hash, MFA secret) is ever exposed; alert
  owners are staff roles, never personal names.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SyncBand = Literal["active", "expected", "stale"]
DeviceProfile = Literal["FACILITATOR", "HOUSEHOLD"]
AlertSeverity = Literal["warning", "critical"]
AlertStatus = Literal["open", "acknowledged", "resolved"]


# ------------------------------------------------------------------ overview


class DeviceBands(BaseModel):
    active: int
    expected: int
    stale: int


class DevicesOverview(BaseModel):
    total: int
    synced_30d: int
    by_band: DeviceBands


class CommunitiesOverview(BaseModel):
    total: int
    active: int


class CohortsOverview(BaseModel):
    total: int
    by_audience: dict[str, int]


class ParticipantsOverview(BaseModel):
    total: int
    active: int
    ivr_opted_in: int


class AlertsOverview(BaseModel):
    open: int
    acknowledged: int
    resolved: int
    critical_open: int


class ProgrammeOverview(BaseModel):
    devices: DevicesOverview
    communities: CommunitiesOverview
    cohorts: CohortsOverview
    participants: ParticipantsOverview
    alerts: AlertsOverview


# ------------------------------------------------------------- communities


class CommunityOut(BaseModel):
    community_code: str
    display_name: str
    county: str | None
    subcounty: str | None
    ward: str | None
    default_language: str
    active: bool
    notes: str | None
    created_at_utc: datetime


class CommunityListItem(CommunityOut):
    cohort_count: int
    device_count: int


class AssignmentOut(BaseModel):
    """Facilitator-assignment history row (§03: replacement/transfer kept)."""

    facilitator_code: str
    facilitator_name: str
    cohort_code: str
    valid_from: str
    valid_to: str | None
    is_current: bool
    note: str | None


class CohortOut(BaseModel):
    group_code: str
    cohort_name: str
    audience: str
    # Legacy seeded/planned size — kept for existing clients; the honest
    # group size is participant_count (active roster rows).
    roster_size: int
    participant_count: int
    active: bool
    start_date: str | None
    target_module: str | None
    meeting_schedule: str | None
    assignments: list[AssignmentOut]


class DeviceOut(BaseModel):
    tablet_device_id: str
    device_profile: DeviceProfile
    asset_tag: str | None
    community_code: str | None
    community_name: str | None
    custodian_code: str | None
    group_cohort_id: str | None
    apk_version: str | None
    active_package_version: str | None
    roster_version: str | None
    last_sync_at_utc: datetime | None
    last_seen_at_utc: datetime | None
    days_since_sync: int | None
    sync_band: SyncBand
    last_queue_rows: int | None
    battery_pct: int | None
    storage_free_gb: int | None
    provisioned_at_utc: datetime
    revoked: bool


class CommunityDetail(BaseModel):
    community: CommunityOut
    cohorts: list[CohortOut]
    devices: list[DeviceOut]


# ----------------------------------------------------------------- cohorts


class CohortListItem(BaseModel):
    group_code: str
    cohort_name: str
    audience: str
    community_code: str | None
    community_name: str | None
    roster_size: int
    participant_count: int
    active: bool
    start_date: str | None
    target_module: str | None
    meeting_schedule: str | None
    facilitator_code: str | None
    facilitator_name: str | None


class CohortSessionStats(BaseModel):
    """Session roll-up for one group (typed projections, honest zeros).

    `attendance_rate_pct` is average attendance: SUM(registered) /
    (active roster size x sessions) — None when the group has no active
    roster to divide by, never a fabricated denominator.
    """

    sessions_total: int
    sessions_completed: int
    last_session_date_local: str | None
    last_session_module_id: str | None
    registered_total: int
    guests_total: int
    attendance_rate_pct: float | None


class CohortDetail(BaseModel):
    """Single-group read model — the delivery-spine hub (admin §03).

    The group is the unit of delivery: this carries the group facts with
    full assignment history, the paged roster in register order (by code),
    the devices that pull this group's roster manifest — a tablet pinned
    to the group (`group_cohort_id`) or hosting a currently assigned
    facilitator, the same scope the device manifest computes
    (roster.py) — and the session stats from the typed delivery
    projections. `participants_total` is the honest row count; MIL and
    HUSBAND cohorts may run roll-call-only with an empty roster.
    """

    cohort: CohortOut
    community: CommunityRef | None
    participants: list[ParticipantOut]
    participants_total: int
    devices: list[DeviceOut]
    sessions: CohortSessionStats


# ------------------------------------------------------------- delivery ----


class SessionListItem(BaseModel):
    """One synced session (typed projection row)."""

    session_uuid: str
    tablet_device_id: str | None
    device_profile: str | None
    delivery_mode: str | None
    audience_track: str | None
    module_id: str | None
    facilitator_code: str | None
    group_cohort_id: str | None
    session_date_local: str | None
    started_at_local: str | None
    ended_at_local: str | None
    completion_status: str | None
    attendees_registered_count: int | None
    attendees_guest_count: int | None
    active_duration_sec: int | None
    quiz_score_pct: float | None
    # Register roll-call truth: attendance rows marked present.
    present_count: int


class AttendanceRowOut(BaseModel):
    """One register roll-call row for a session (codes only, §04)."""

    attendance_uuid: str
    session_uuid: str
    group_cohort_id: str | None
    participant_code: str | None
    display_label: str | None
    present: bool | None
    pin_display: str | None
    ivr_linked: bool | None
    ivr_mobile_masked: str | None
    ivr_link_consent: bool | None
    recorded_at_local: str | None


class SessionDetail(BaseModel):
    session: SessionListItem
    attendance: list[AttendanceRowOut]


# ------------------------------------------------------------- participants


class ParticipantOut(BaseModel):
    """Coded participant — deliberately minimal on the wire (§04 privacy).

    `display_name` is the RESTRICTED master-roster field: server-side
    only, admin-authenticated reads, never in the device roster manifest
    (display_label stays code-derived), never in the WFP/M&E exports."""

    participant_code: str
    cohort_code: str
    display_name: str | None = None
    preferred_language: str
    active: bool
    ivr_opt_in: bool
    ivr_consent_at_utc: datetime | None
    # OPTIONAL register PIN (walkthrough 04): None = not provisioned; the
    # tablet register hides the PIN affordance for this participant.
    pin_display: str | None = None


class ParticipantConsentPatchRequest(BaseModel):
    """Record or withdraw IVR consent (audited, ADMIN only). Consent is
    voluntary and separate from registration; recording it stamps the
    time, withdrawing clears the stamp — the audit row is the ledger."""

    ivr_opt_in: bool
    consent_note: str = Field(default="", max_length=200)


class ParticipantPinPatchRequest(BaseModel):
    """Provision, rotate, or clear a participant's OPTIONAL register PIN.

    This is the "provisioned separately" path (§04): PINs never travel
    through bulk imports. A null pin clears it — the tablet register hides
    the PIN affordance for that participant until one is provisioned.
    """

    pin: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class CohortRef(BaseModel):
    group_code: str
    cohort_name: str
    audience: str


class CommunityRef(BaseModel):
    community_code: str
    display_name: str


class ParticipantDetail(BaseModel):
    participant: ParticipantOut
    cohort: CohortRef
    community: CommunityRef | None


# ------------------------------------------------------------ facilitators


class FacilitatorListItem(BaseModel):
    facilitator_code: str
    display_name: str
    status: str
    languages: list[str]
    device_id: str | None
    # The tablet keypad code the facilitator types to sign in (walkthrough
    # 03). None = not provisioned — they cannot sign in until the admin sets
    # one. The admin portal shows it so staff can hand it to the facilitator
    # and verify device sign-in during training.
    login_code: str | None = None
    # The schema has no facilitator.community column: community is derived
    # from the facilitator's tablet (every facilitator owns exactly one).
    community_code: str | None
    community_name: str | None
    cohort_codes: list[str]


class FacilitatorDetail(BaseModel):
    facilitator: FacilitatorListItem
    assignments: list[AssignmentOut]
    device: DeviceOut | None


# ------------------------------------------------------------------ alerts


class AlertOut(BaseModel):
    alert_code: str
    severity: AlertSeverity
    alert_type: str
    title: str
    affected_kind: str
    affected_ref: str
    recommended_action: str | None
    status: AlertStatus
    owner: str | None
    occurrences: int
    first_occurred_at_utc: datetime
    latest_occurred_at_utc: datetime
    resolution_note: str | None


class AcknowledgeAlertRequest(BaseModel):
    """Optional owner label shown in the alert queue."""

    owner: str | None = Field(default=None, max_length=64)


class ResolveAlertRequest(BaseModel):
    """Optional closing note recorded with the resolution event."""

    resolution_note: str | None = Field(default=None, max_length=2000)


class AlertEventOut(BaseModel):
    """One lifecycle action on an alert — the incident history."""

    id: str
    action: Literal["acknowledged", "resolved"]
    actor_email: str
    note: str | None
    created_at_utc: datetime

# ------------------------------------------------- roster write requests ----

CODE_FIELD = Field(min_length=3, max_length=32, pattern=r"^[A-Z0-9-]+$")


class CreateFacilitatorRequest(BaseModel):
    facilitator_code: str = CODE_FIELD
    display_name: str = Field(min_length=1, max_length=120)
    email: str | None = Field(default=None, max_length=255)
    languages: str = Field(default="samburu", max_length=120)
    status: Literal["active", "on_leave"] = "active"
    device_id: str | None = Field(default=None, max_length=32)
    # Numeric keypad code the facilitator types on the tablet (walkthrough 03).
    # NULL = not provisioned; that facilitator cannot log in on a tablet until
    # the admin sets one.
    login_code: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class CreateCommunityRequest(BaseModel):
    community_code: str = CODE_FIELD
    display_name: str = Field(min_length=1, max_length=120)
    county: str | None = Field(default=None, max_length=64)
    subcounty: str | None = Field(default=None, max_length=64)
    ward: str | None = Field(default=None, max_length=64)
    default_language: str = Field(default="samburu", max_length=16)
    notes: str | None = None
    active: bool = True


class CreateCohortRequest(BaseModel):
    group_code: str = CODE_FIELD
    audience: Literal["MIL", "HUSBAND", "PBW"]
    cohort_name: str = Field(min_length=1, max_length=120)
    start_date: str | None = Field(default=None, max_length=16)
    target_module: str | None = Field(default=None, max_length=32)
    meeting_schedule: str | None = Field(default=None, max_length=120)
    roster_size: int = Field(default=0, ge=0)
    active: bool = True
    # Initial facilitator assignment (optional — can be assigned later).
    facilitator_code: str | None = Field(default=None, max_length=32)
    valid_from: str | None = Field(default=None, max_length=16)


class AssignFacilitatorRequest(BaseModel):
    facilitator_code: str = Field(min_length=3, max_length=32)
    valid_from: str = Field(min_length=1, max_length=16)
    valid_to: str | None = Field(default=None, max_length=16)
    note: str | None = Field(default=None, max_length=255)


class CreateParticipantRequest(BaseModel):
    """Single participant create — the bulk import's per-row logic, one row.

    The cohort determines the audience (no audience field to get wrong);
    language and status are the same closed sets the bulk import accepts.
    """

    participant_code: str = Field(min_length=3, max_length=48, pattern=r"^[A-Z0-9-]+$")
    group_code: str = Field(min_length=3, max_length=32)
    # RESTRICTED master-roster name (PRV-02): admin-side only; optional.
    display_name: str | None = Field(default=None, max_length=120)
    preferred_language: Literal["samburu", "sw"] = "samburu"
    status: Literal["active", "inactive"] = "active"
    # OPTIONAL register PIN (§04: credentials are provisioned separately,
    # never bulk-imported). Null = no PIN; the tablet register hides the
    # PIN affordance for this participant.
    pin: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class ParticipantPatchRequest(BaseModel):
    """Partial participant edit — master-roster fields only.

    The code and cohort are the roster keys and never move; consent and
    PIN have their own dedicated, audited endpoints. Only the fields
    present in the body are applied. The audit row records the touched
    FIELD NAMES, never the name value (PRV-02: no names in logs).
    """

    display_name: str | None = Field(default=None, max_length=120)
    preferred_language: Literal["samburu", "sw"] | None = None
    status: Literal["active", "inactive"] | None = None


class CohortPatchRequest(BaseModel):
    """Partial cohort metadata edit.

    Only non-key, non-linked fields are editable: group_code is the stable
    roster key, audience fixes the content track participants were
    recruited for, and community_id is the device/participant interlink —
    none of them move here.
    """

    cohort_name: str | None = Field(default=None, min_length=1, max_length=120)
    start_date: str | None = Field(default=None, max_length=16)
    target_module: str | None = Field(default=None, max_length=32)
    meeting_schedule: str | None = Field(default=None, max_length=120)
    roster_size: int | None = Field(default=None, ge=0)
    active: bool | None = None



class FacilitatorPatchRequest(BaseModel):
    """Partial facilitator metadata edit.

    facilitator_code is the stable roster key and device_id is the device
    interlink (device custody moves through assignments) — neither is
    editable here. As with the cohort patch, a field set to null means
    "not supplied", so nullable columns are not cleared through this
    endpoint.
    """

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    email: str | None = Field(default=None, max_length=255)
    languages: str | None = Field(default=None, max_length=120)
    status: Literal["active", "on_leave"] | None = None
    staff_reference: str | None = Field(default=None, max_length=64)
    # Tablet keypad code (walkthrough 03). Null = "not supplied" (this
    # endpoint provisions/rotates; revoking a code entirely happens by
    # setting the facilitator on_leave, which the tablet honours at its
    # next roster pull).
    login_code: str | None = Field(default=None, pattern=r"^\d{4,8}$")


class DeleteResult(BaseModel):
    """Confirmation for a guarded hard delete (the audit row is the ledger)."""

    entity: str
    code: str
    deleted: bool = True

# --------------------------------------------------- edits + bulk imports --


class CommunityPatchRequest(BaseModel):
    """Partial community edit — archive is active=False."""

    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    county: str | None = Field(default=None, max_length=64)
    subcounty: str | None = Field(default=None, max_length=64)
    ward: str | None = Field(default=None, max_length=64)
    default_language: str | None = Field(default=None, max_length=16)
    notes: str | None = None
    active: bool | None = None


class DeviceAssignmentRequest(BaseModel):
    """Assign a tablet to a community (optionally to a cohort inside it)."""

    community_code: str = Field(min_length=3, max_length=32)
    group_code: str | None = Field(default=None, max_length=32)


class BulkImportRequest(BaseModel):
    """CSV text using the portal upload templates as the header contract."""

    csv: str = Field(min_length=10, max_length=2_000_000)


class BulkRowResult(BaseModel):
    row: int
    status: Literal["created", "updated", "error"]
    code: str | None
    error: str | None


class BulkImportResult(BaseModel):
    created_count: int
    error_count: int
    rows: list[BulkRowResult]


# ------------------------------------------------------ support contacts ----


class SupportContactOut(BaseModel):
    """Offline help-directory entry. Phone is stored in full — these are
    institutional service numbers the tablet dials, not participant PII."""

    contact_id: str
    role: str
    scope_type: Literal["global", "community"]
    community_code: str | None
    phone: str
    escalation_phone: str | None
    languages: list[str]
    operating_hours: str
    active_from: str | None
    active_to: str | None
    display_priority: int
    status: Literal["active", "inactive"]
    updated_at_utc: datetime


class SupportContactAddRequest(BaseModel):
    contact_id: str = Field(min_length=3, max_length=16, pattern=r"^[A-Z0-9-]+$")
    role: str = Field(min_length=2, max_length=120)
    scope_type: Literal["global", "community"]
    community_code: str | None = None
    phone: str = Field(min_length=7, max_length=32, pattern=r"^[+0-9 ()-]+$")
    escalation_phone: str | None = Field(default=None, max_length=32)
    languages: list[str] = Field(default_factory=lambda: ["samburu"])
    operating_hours: str = Field(default="", max_length=120)
    active_from: str | None = Field(default=None, max_length=10)
    active_to: str | None = Field(default=None, max_length=10)
    display_priority: int = Field(default=100, ge=1, le=999)


class SupportContactPatchRequest(BaseModel):
    role: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = Field(default=None, min_length=7, max_length=32)
    escalation_phone: str | None = Field(default=None, max_length=32)
    languages: list[str] | None = None
    operating_hours: str | None = Field(default=None, max_length=120)
    active_from: str | None = Field(default=None, max_length=10)
    active_to: str | None = Field(default=None, max_length=10)
    display_priority: int | None = Field(default=None, ge=1, le=999)
    status: Literal["active", "inactive"] | None = None
