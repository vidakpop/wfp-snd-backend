"""Roster manifest, the device-facing truth the tablet pulls and caches.

The facilitator tablet works offline for weeks (spec §6). It boots from the
roster cached in its SQLCipher store and refreshes ONLY when the backend is
reachable AND the manifest changed (version-gated pull, §2 architecture note
"pulled and stored locally, updates only when online and there is change").

Contract notes (additive-only evolution, same policy as sync.py):
  - ``facilitators`` lists every facilitator linked to this tablet via
    ``Facilitator.device_id``, the code the facilitator types at login
    verifies against THIS list, offline, forever.
  - ``groups`` lists the cohorts currently assigned to those facilitators
    (``facilitator_assignments.is_current``), active only.
  - ``participants`` lists the active participants of those groups, with an
    OPTIONAL ``pin`` (NULL = not provisioned; the register adapts).
  - ``features`` tells the tablet which register affordances the programme
    has actually provisioned so the UI never shows a dead control
    (e.g. no PINs anywhere -> the register hides the PIN column entirely).
  - ``support_contacts`` are the active Help numbers: programme-wide ones and
    those of the communities this tablet's groups belong to.
  - ``changed=false`` answers carry empty collections: the client keeps its
    cache; nothing is re-sent.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class RosterFacilitator(BaseModel):
    """`code` is the numeric login code typed on the tablet keypad (may be
    NULL when the admin has not provisioned one, the tablet login then
    cannot verify that facilitator). `reference` is the stable facilitator_code."""

    code: str | None = Field(None, examples=["1234"])
    reference: str = Field(..., examples=["FAC-001"])
    display_name: str = Field(..., examples=["Facilitator 01"])
    status: str = Field(..., examples=["active"])  # active | on_leave


class RosterGroup(BaseModel):
    group_code: str = Field(..., examples=["GRP-SMBC-MIL-01"])
    audience: str = Field(..., examples=["MIL"])  # MIL | HUSBAND | PBW
    display_name: str = Field(..., examples=["Group 01"])
    # Archived groups still sync (historical sessions stay readable) but the
    # device register/change-group pickers hide them (Phase 1A A05).
    active: bool = True


class RosterParticipant(BaseModel):
    participant_code: str = Field(..., examples=["GRP-SMBC-MIL-01-P01"])
    group_code: str = Field(..., examples=["GRP-SMBC-MIL-01"])
    display_label: str = Field(..., examples=["Participant 01"])
    # Roster name for the facilitator's roll-call register (encrypted at
    # rest on device; still never in exports/analytics/audit). None when
    # the admin has not recorded one, the register falls back to the
    # code-derived label.
    display_name: str | None = Field(None, examples=["Namunyak Ntapaiya"])
    pin: str | None = Field(None, examples=["0182"])
    # True when the admin already recorded an IVR-linked phone for this
    # participant (consent + captured), the register then shows Linked
    # instead of offering the link flow again.
    ivr_linked: bool = False
    active: bool = True


class RosterFeatures(BaseModel):
    """Programme-level register affordances, admin-driven, never hardcoded UI."""

    participant_pins: bool = Field(
        ..., description="True when at least one participant carries a PIN"
    )
    ivr_linkage: bool = Field(
        True,
        description="True while the IVR reinforcement programme is active",
    )


class RosterSupportContact(BaseModel):
    """One number on the tablet's Help sheet, in the admin's display order."""

    role: str = Field(..., examples=["Maralal clinic"])
    phone: str
    escalation_phone: str | None = None
    operating_hours: str = ""


class RosterManifest(BaseModel):
    roster_version: str = Field(
        ..., examples=["a1b2c3d4e5f6"], description="Content hash of the manifest"
    )
    changed: bool = Field(
        ..., description="False when client_version matches, keep the cache"
    )
    facilitators: list[RosterFacilitator] = []
    groups: list[RosterGroup] = []
    participants: list[RosterParticipant] = []
    support_contacts: list[RosterSupportContact] = []
    features: RosterFeatures
