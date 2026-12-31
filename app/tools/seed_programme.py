"""Programme seed — the canonical demo universe mirrored from the frontend.

Source of truth: wfp-snd-admin/src/lib/demo/registry.ts (+ participants.ts,
devices.ts, facilitators.ts, alerts.ts). The DB and the admin frontend tell
ONE story:

  5 communities · 13 cohorts · 9 facilitators (+13 assignment-history rows)
  20 tablets (TAB-SMB-C-001…010 facilitator · TAB-SMB-H-001…010 household)
  332 named roster participants across every cohort (80+50+40+30 PBW
  rotations · 18+16+19+13 MIL · 17+15+14 HUSBAND · 20 archived rotation)
  Facilitator login codes for the tablet keypad (FAC-001 → 1234 …)
  Typed session projections + roll-call attendance for the group pages
  8 operational alerts (§13), statuses mostly open.

Every active cohort carries a real roster with names (the register PINs are
provisioned for a subset — NULL means the tablet register hides the PIN
affordance for that participant). Sessions and attendance rows are the
typed projections an online sync would have produced: completed modules
behind each cohort's target, roll-call present/absent per participant.

Idempotency: every entity is looked up by its natural key and INSERTed only
if missing — safe to re-run, never duplicates.

Re-run semantics (strictly INSERT-only, per ticket):
- Existing rows are never updated. In particular a bare placeholder device
  created earlier by app/tools/seed_dev.py keeps its NULL registry facts —
  backfill such rows manually if you need the full fleet story.
- Timestamps are FIXED demo facts anchored at the registry's as-of moment
  (2026-12-28 18:00 EAT), NOT refreshed per run. Sync ages therefore drift
  forward in real time relative to now(), exactly like the frontend's demo
  clock: as of the 2026-12-29 seeding day the fleet reads 12 active /
  5 expected / 3 stale with 17 of 20 synced within 30 days.

Adaptations (schema is fixed, no new migrations):
- storage_free_gb: the registry reports fractional GB; the column is
  INTEGER, so values are rounded to whole GB.
- The registry's device→assignments[] list has no table; group_cohort_id
  stores the device's primary (first-listed) cohort code, NULL for spares.
- The registry's content_assigned release (v1.2.0) has no column; the
  installed release lives in active_package_version.
- msisdn_hash is a synthetic sha256(salt:participant_code) for opted-in
  participants — no real phone numbers exist in demo data by construction.

Usage:  .venv/bin/python -m app.tools.seed_programme
Reset:  .venv/bin/python -m app.tools.reset_demo --yes   (wipe + reseed)
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.models import (
    AlertRecord,
    AttendanceRecord,
    Cohort,
    Community,
    Facilitator,
    FacilitatorAssignment,
    Participant,
    SessionRecord,
    TabletDevice,
)

DEMO_AS_OF = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)  # 2026-12-28 18:00 EAT
APP_VERSION = "v1.0.0"
ASSIGNED_CONTENT_RELEASE = "v1.2.0"
CURRENT_ROSTER_VERSION = "v3"


def _eat(moment: str) -> datetime:
    """Parse an EAT (+03:00) ISO moment into an aware UTC datetime."""
    return datetime.fromisoformat(moment).astimezone(UTC)


def _at(days_before: int, time_eat: str) -> datetime:
    """Mirror of registry.ts at(): `days_before` the demo as-of, at EAT time."""
    day = (DEMO_AS_OF + timedelta(hours=3) - timedelta(days=days_before)).date()
    return _eat(f"{day.isoformat()}T{time_eat}:00+03:00")


# ------------------------------------------------------------------ communities

_COMMUNITIES = [
    {
        "community_code": "COM-SMBC",
        "display_name": "Maralal Central",
        "county": "Samburu",
        "subcounty": "Samburu Central",
        "ward": "Maralal",
        "default_language": "samburu",
        "notes": (
            "Sessions at the church compound next to the market. Reliable network "
            "coverage at the market square; weekly sync visits on Tuesdays."
        ),
        "registered_on": "2026-08-10",
    },
    {
        "community_code": "COM-SGTM",
        "display_name": "Suguta Marmar",
        "county": "Samburu",
        "subcounty": "Samburu Central",
        "ward": "Suguta Marmar",
        "default_language": "samburu",
        "notes": (
            "Meetings at the dispensary hall. Facilitator brings devices to the "
            "Maralal office for sync every fortnight."
        ),
        "registered_on": "2026-09-08",
    },
    {
        "community_code": "COM-ANGN",
        "display_name": "Angata Nanyukie",
        "county": "Samburu",
        "subcounty": "Samburu North",
        "ward": "Angata Nanyukie",
        "default_language": "samburu",
        "notes": (
            "Accessed via the Baragoi road. Attendance drops on market days, so "
            "group sessions are scheduled on Fridays."
        ),
        "registered_on": "2026-09-22",
    },
    {
        "community_code": "COM-BARG",
        "display_name": "Baragoi",
        "county": "Samburu",
        "subcounty": "Samburu North",
        "ward": "Baragoi",
        "default_language": "samburu",
        "notes": (
            "Two facilitator-guided cohorts share the MOH meeting hall; morning "
            "slots alternate to avoid overlap."
        ),
        "registered_on": "2026-10-27",
    },
    {
        "community_code": "COM-ARCP",
        "display_name": "Archer's Post",
        "county": "Samburu",
        "subcounty": "Samburu East",
        "ward": "Waso",
        "default_language": "samburu",
        "notes": (
            "Household rotation tablets pending delivery; the PBW household cohort "
            "temporarily shares the facilitator tablet."
        ),
        "registered_on": "2026-11-06",
    },
]


# --------------------------------------------------------------------- cohorts

_COHORTS = [
    # group_code, community, audience, cohort_name, start, module, schedule, roster, active
    ("GRP-SMBC-PBW-01", "COM-SMBC", "PBW", "PBW household rotation 1", "2026-08-24", "PBW12",
     "Weekly rotation · devices collected at the Tuesday market", 20, False),  # archived 2026-10-15
    ("GRP-SMBC-MIL-01", "COM-SMBC", "MIL", "Mothers-in-law group 1", "2026-09-14", "MIL03",
     "Thursdays 10:00 · church hall", 18, True),
    ("GRP-SMBC-HUSB-01", "COM-SMBC", "HUSBAND", "Husbands group 1", "2026-09-17", "HUSB02",
     "Saturdays 14:00 · church hall", 17, True),
    ("GRP-SMBC-PBW-03", "COM-SMBC", "PBW", "PBW household rotation 3", "2026-10-05", "PBW05",
     "Weekly rotation · devices collected at the Tuesday market", 80, True),
    ("GRP-SGTM-MIL-01", "COM-SGTM", "MIL", "Mothers-in-law group 1", "2026-09-14", "MIL04",
     "Mondays 15:00 · dispensary hall", 16, True),
    ("GRP-SGTM-PBW-01", "COM-SGTM", "PBW", "PBW household rotation 1", "2026-09-28", "PBW04",
     "Fortnightly rotation · dispensary hand-over point", 50, True),
    ("GRP-ANGN-HUSB-01", "COM-ANGN", "HUSBAND", "Husbands group 1", "2026-10-02", "HUSB01",
     "Fridays 11:00 · school compound", 15, True),
    ("GRP-ANGN-PBW-02", "COM-ANGN", "PBW", "PBW household rotation 2", "2026-10-16", "PBW03",
     "Weekly rotation · Friday session hand-over", 40, True),
    ("GRP-BARG-MIL-01", "COM-BARG", "MIL", "Mothers-in-law group 1", "2026-11-02", "MIL01",
     "Tuesdays 09:00 · MOH meeting hall", 19, True),
    ("GRP-BARG-HUSB-01", "COM-BARG", "HUSBAND", "Husbands group 1", "2026-11-05", "HUSB01",
     "Thursdays 09:00 · MOH meeting hall", 14, True),
    ("GRP-ARCP-MIL-01", "COM-ARCP", "MIL", "Mothers-in-law group 1", "2026-11-09", "MIL02",
     "Wednesdays 10:00 · community hall", 13, True),
    ("GRP-ARCP-PBW-01", "COM-ARCP", "PBW", "PBW household rotation 1", "2026-11-16", "PBW02",
     "Weekly rotation · market hand-over point", 30, True),
    ("GRP-ARCP-HUSB-01", "COM-ARCP", "HUSBAND", "Husbands group 1", "2027-01-11", "HUSB01",
     None, 0, False),  # planned; roster not yet set
]


# --------------------------------------------------------------------- devices

# sync/attempt: (days before as-of, EAT "HH:MM") or None; storage in GB is
# rounded to the column's INTEGER. queue/battery/storage = last report, None
# when never connected. installed/roster override the fleet defaults.
_DEVICES = [
    # --- facilitator tablets (one per facilitator; C-007/C-008 cover two cohorts) ---
    dict(id="TAB-SMB-C-001", asset="WFP-SND-0001", profile="FACILITATOR", community="COM-SMBC",
         custodian="FAC-001", group="GRP-SMBC-MIL-01", sync=(1, "08:42"),
         queue=0, battery=86, storage=6.4),
    dict(id="TAB-SMB-C-002", asset="WFP-SND-0002", profile="FACILITATOR", community="COM-SMBC",
         custodian="FAC-002", group="GRP-SMBC-HUSB-01", sync=(2, "17:05"),
         queue=2, battery=91, storage=7.1),
    dict(id="TAB-SMB-C-003", asset="WFP-SND-0003", profile="FACILITATOR", community="COM-SGTM",
         custodian="FAC-003", group="GRP-SGTM-MIL-01", sync=(4, "11:20"),
         queue=1, battery=64, storage=5.2),
    # Walkthrough drill-down device: overdue, v1.1.0 package download interrupted.
    dict(id="TAB-SMB-C-004", asset="WFP-SND-0004", profile="FACILITATOR", community="COM-SGTM",
         custodian="FAC-004", group="GRP-SGTM-PBW-01", sync=(10, "09:47"),
         installed="v1.1.0", roster="v2", queue=36, battery=54, storage=3.1),
    dict(id="TAB-SMB-C-005", asset="WFP-SND-0005", profile="FACILITATOR", community="COM-ANGN",
         custodian="FAC-005", group="GRP-ANGN-HUSB-01", sync=(3, "14:12"),
         queue=0, battery=78, storage=8.0),
    dict(id="TAB-SMB-C-006", asset="WFP-SND-0006", profile="FACILITATOR", community="COM-ANGN",
         custodian="FAC-006", group="GRP-ANGN-PBW-02", sync=(5, "09:58"),
         queue=3, battery=72, storage=6.9),
    dict(id="TAB-SMB-C-007", asset="WFP-SND-0007", profile="FACILITATOR", community="COM-BARG",
         custodian="FAC-007", group="GRP-BARG-MIL-01", sync=(9, "16:33"),
         queue=5, battery=68, storage=4.7),
    dict(id="TAB-SMB-C-008", asset="WFP-SND-0008", profile="FACILITATOR", community="COM-ARCP",
         custodian="FAC-008", group="GRP-ARCP-MIL-01", sync=(2, "10:26"),
         queue=0, battery=83, storage=7.4),
    dict(id="TAB-SMB-C-009", asset="WFP-SND-0009", profile="FACILITATOR", community="COM-SGTM",
         custodian="FAC-009", group="GRP-SGTM-PBW-01", sync=(6, "13:04"),
         queue=1, battery=59, storage=5.8),
    # Hub spare: last batch failed the server-side commit; retrying with backoff.
    dict(id="TAB-SMB-C-010", asset="WFP-SND-0010", profile="FACILITATOR", community="COM-SMBC",
         custodian=None, group=None, sync=(38, "17:30"), attempt=(38, "18:02"),
         registered="2026-10-02", installed="v1.1.0", roster="v2",
         queue=128, battery=23, storage=2.6),
    # --- household rotation tablets (GRP-SMBC-PBW-03 · Maralal Central) ---
    dict(id="TAB-SMB-H-001", asset="WFP-SND-0021", profile="HOUSEHOLD", community="COM-SMBC",
         custodian="GRP-SMBC-PBW-03-P02", group="GRP-SMBC-PBW-03", sync=(3, "09:40"),
         queue=2, battery=82, storage=6.8),
    dict(id="TAB-SMB-H-002", asset="WFP-SND-0022", profile="HOUSEHOLD", community="COM-SMBC",
         custodian="GRP-SMBC-PBW-03-P05", group="GRP-SMBC-PBW-03", sync=(2, "08:55"),
         queue=1, battery=77, storage=7.0),
    # Damaged in rotation — see the exception in the custody register.
    dict(id="TAB-SMB-H-003", asset="WFP-SND-0023", profile="HOUSEHOLD", community="COM-SMBC",
         custodian="GRP-SMBC-PBW-03-P07", group="GRP-SMBC-PBW-03", sync=(1, "16:20"),
         queue=8, battery=43, storage=4.4),
    dict(id="TAB-SMB-H-004", asset="WFP-SND-0024", profile="HOUSEHOLD", community="COM-SMBC",
         custodian="GRP-SMBC-PBW-03-P08", group="GRP-SMBC-PBW-03", sync=(8, "12:10"),
         installed="v1.1.0", queue=14, battery=71, storage=5.9),
    # --- household rotation tablets (GRP-SGTM-PBW-01 · Suguta Marmar) ---
    dict(id="TAB-SMB-H-005", asset="WFP-SND-0025", profile="HOUSEHOLD", community="COM-SGTM",
         custodian="GRP-SGTM-PBW-01-P10", group="GRP-SGTM-PBW-01", sync=(4, "10:25"),
         queue=5, battery=38, storage=3.4),
    dict(id="TAB-SMB-H-006", asset="WFP-SND-0026", profile="HOUSEHOLD", community="COM-SGTM",
         custodian="GRP-SGTM-PBW-01-P11", group="GRP-SGTM-PBW-01", sync=(13, "16:40"),
         installed="v1.1.0", queue=22, battery=55, storage=2.9),
    # Checksum of the v1.1 package failed — retained last good version.
    dict(id="TAB-SMB-H-007", asset="WFP-SND-0027", profile="HOUSEHOLD", community="COM-SGTM",
         custodian="GRP-SGTM-PBW-01-P12", group="GRP-SGTM-PBW-01", sync=(13, "09:30"),
         installed="v1.0.0", queue=41, battery=49, storage=2.2),
    # --- household rotation tablets (GRP-ANGN-PBW-02 · Angata Nanyukie) ---
    dict(id="TAB-SMB-H-008", asset="WFP-SND-0028", profile="HOUSEHOLD", community="COM-ANGN",
         custodian="GRP-ANGN-PBW-02-P13", group="GRP-ANGN-PBW-02", sync=(1, "11:15"),
         queue=0, battery=90, storage=8.3),
    # Overdue return, offline since 23 Nov — battery critical at last report.
    dict(id="TAB-SMB-H-009", asset="WFP-SND-0029", profile="HOUSEHOLD", community="COM-ANGN",
         custodian="GRP-ANGN-PBW-02-P16", group="GRP-ANGN-PBW-02", sync=(35, "17:12"),
         installed="v1.1.0", roster="v2", queue=64, battery=12, storage=0.4),
    # Registered 22 Dec, deployed to household, has never connected.
    dict(id="TAB-SMB-H-010", asset="WFP-SND-0030", profile="HOUSEHOLD", community="COM-ANGN",
         custodian="GRP-ANGN-PBW-02-P17", group="GRP-ANGN-PBW-02", sync=None,
         registered="2026-12-22", queue=None, battery=None, storage=None),
]


# ---------------------------------------------------------------- facilitators

_FACILITATORS = [
    # code, display_name, languages csv, status, device, login_provisioning,
    # tablet keypad login code
    ("FAC-001", "Grace Naserian", "samburu,sw", "active",
     "TAB-SMB-C-001", "tablet_only", "1234"),
    ("FAC-002", "Peter Lemoi", "samburu,sw,en", "active",
     "TAB-SMB-C-002", "tablet_only", "2345"),
    ("FAC-003", "Joyce Lenkolae", "samburu,turkana", "active",
     "TAB-SMB-C-003", "tablet_only", "3456"),
    ("FAC-004", "Samuel Letipila", "samburu", "on_leave",
     "TAB-SMB-C-004", "suspended", None),
    ("FAC-005", "Agnes Nasieku", "samburu,sw", "active",
     "TAB-SMB-C-005", "tablet_only", "4567"),
    ("FAC-006", "Michael Parsaloi", "samburu,en", "active",
     "TAB-SMB-C-006", "tablet_only", "5678"),
    ("FAC-007", "Diana Lelei", "samburu,turkana", "active",
     "TAB-SMB-C-007", "tablet_only", "6789"),
    ("FAC-008", "Joseph Parsantoi", "samburu,sw,en", "active",
     "TAB-SMB-C-008", "tablet_only", "7890"),
    ("FAC-009", "Naomi Lekenyai", "samburu,turkana", "active",
     "TAB-SMB-C-009", "tablet_only", "8901"),
]


# Assignment history (§03: replacement/transfer preserved).
# facilitator, group, valid_from, valid_to, is_current, change_note
_ASSIGNMENTS = [
    ("FAC-001", "GRP-SMBC-MIL-01", "2026-02-02", None, True,
     "Initial roster assignment from approved import ROST-2026-01-15."),
    ("FAC-001", "GRP-SMBC-PBW-03", "2026-10-12", None, True,
     "Household rotation custodianship received from FAC-003 on their transfer to "
     "Suguta Marmar; rotation schedule unchanged."),
    ("FAC-002", "GRP-SMBC-HUSB-01", "2026-02-04", None, True,
     "Initial roster assignment from approved import ROST-2026-01-15."),
    ("FAC-003", "GRP-SMBC-PBW-03", "2026-10-05", "2026-10-12", False,
     "Rotation custodianship ended on relocation to Suguta Marmar; the household "
     "rotation passed to FAC-001."),
    ("FAC-003", "GRP-SGTM-MIL-01", "2026-10-12", None, True,
     "Transfer from the Maralal Central household rotation GRP-SMBC-PBW-03 "
     "(custodianship passed to FAC-001; audited transfer AUD-2026-0401)."),
    ("FAC-004", "GRP-SGTM-PBW-01", "2026-09-28", "2026-11-30", False,
     "Ended on approved leave; group handed over to replacement FAC-009 with "
     "two-day overlap for handover."),
    ("FAC-005", "GRP-ANGN-HUSB-01", "2026-02-09", None, True,
     "Initial roster assignment from approved import ROST-2026-01-15."),
    ("FAC-006", "GRP-ANGN-PBW-02", "2026-04-06", None, True,
     "Initial roster assignment from approved import ROST-2026-02-20."),
    ("FAC-007", "GRP-BARG-HUSB-01", "2026-05-04", None, True,
     "Initial roster assignment from approved import ROST-2026-02-20."),
    ("FAC-007", "GRP-BARG-MIL-01", "2026-11-02", None, True,
     "Second Baragoi cohort received at activation — multiple groups per "
     "facilitator per approved rules."),
    ("FAC-008", "GRP-ARCP-MIL-01", "2026-06-01", None, True,
     "Initial roster assignment from approved import ROST-2026-02-20."),
    ("FAC-008", "GRP-ARCP-PBW-01", "2026-11-16", None, True,
     "Household rotation custodian for the Archer's Post PBW cohort; rotation "
     "tablets pending delivery."),
    ("FAC-009", "GRP-SGTM-PBW-01", "2026-11-28", None, True,
     "Replacement assignment covering FAC-004 during approved leave; overlap "
     "handover 28–30 Nov 2026."),
]


# ---------------------------------------------------------------- participants


# Every cohort carries a real, named roster (the register is a group's roll —
# its size IS the number of participants on it). Sizes match each cohort's
# roster_size so the seeded universe is coherent end to end; the planned
# GRP-ARCP-HUSB-01 rotation stays empty (active=False, roster not recruited).
# hand: n -> (language, active, ivr_opt_in, consent "YYYY-MM-DD" | None)
# bulk (from first_generated): language cycles by n % len(languages);
# active unless n % 17 == 0; ivr_opt_in for the minority n % 10 in (2,5,9).
# names: deterministic per (audience, n) from the pools below — realistic
# Samburu demo names, distinct from the recurring character cast.
# pins: register PINs for the first `pin_count` rows (the tablet register
# shows the PIN affordance only for provisioned participants).

_FEMALE_FIRSTS = [
    "Namunyak", "Nkunei", "Nasieku", "Nabulu", "Ndito",
    "Peiyo", "Yiankini", "Nasuru", "Agnes", "Mary",
    "Esther", "Alice", "Sarah", "Rebecca", "Naomi",
    "Hannah", "Jane", "Ann", "Ruth", "Zipora",
]
_MALE_FIRSTS = [
    "Lemoi", "Lenkolae", "Letipila", "Parsaloi", "Lelei",
    "Parsantoi", "Lekenyai", "Lemayan", "Lolkungu", "Parsisu",
    "Joseph", "Peter", "Samuel", "David", "John",
    "Michael", "Simon", "Thomas", "Paul", "Jacob",
]
_SECOND_NAMES = [
    "Ntapaiya", "Lekurai", "Leparmarai", "Sirono", "Parkiso",
    "Kisio", "Lenkaya", "Ndungu", "Lentukunani", "Parsantei",
]


def _demo_name(audience: str, n: int) -> str:
    """Deterministic realistic demo name, unique within a group."""
    firsts = _FEMALE_FIRSTS if audience != "HUSBAND" else _MALE_FIRSTS
    i = n - 1
    first = firsts[i % len(firsts)]
    second = _SECOND_NAMES[(i * 7) % len(_SECOND_NAMES)]
    return f"{first} {second}"


def _demo_pin(n: int) -> str:
    """Deterministic 4-digit register PIN (no leading-zero ambiguity)."""
    return f"{(241 * n + 173) % 9000 + 1000}"


_PARTICIPANT_PLANS = [
    {
        "group_code": "GRP-SMBC-PBW-03",
        "roster": 80,
        "first_generated": 9,
        "pin_count": 0,
        "languages": ["samburu", "samburu", "sw", "samburu", "turkana", "sw", "samburu", "samburu"],
        "hand": {
            1: ("samburu", True, True, "2026-12-22"),
            2: ("samburu", True, True, "2026-12-21"),
            3: ("sw", True, False, None),
            4: ("samburu", True, False, None),  # consent withdrawn 18 Dec
            5: ("samburu", True, False, None),
            6: ("samburu", False, False, None),
            7: ("turkana", True, True, "2026-12-20"),
            8: ("samburu", True, False, None),
        },
    },
    {
        "group_code": "GRP-SGTM-PBW-01",
        "roster": 50,
        "first_generated": 5,
        "pin_count": 0,
        "languages": ["samburu", "sw", "samburu", "samburu", "sw"],
        "hand": {
            1: ("samburu", True, True, "2026-12-22"),
            2: ("sw", True, False, None),
            3: ("samburu", True, False, None),
            4: ("samburu", False, False, None),
        },
    },
    {
        "group_code": "GRP-ANGN-PBW-02",
        "roster": 40,
        "first_generated": 3,
        "pin_count": 0,
        "languages": ["samburu", "samburu", "sw", "turkana"],
        "hand": {
            1: ("samburu", True, True, "2026-12-17"),
            2: ("samburu", True, False, None),
        },
    },
    {
        "group_code": "GRP-ARCP-PBW-01",
        "roster": 30,
        "first_generated": 3,
        "pin_count": 0,
        "languages": ["samburu", "sw", "samburu"],
        "hand": {
            1: ("samburu", True, True, "2026-12-15"),
            2: ("sw", True, False, None),
        },
    },
    # Group-session cohorts (MIL + HUSBAND): roll-call rosters with PINs
    # provisioned for the first rows (walkthrough 04 register).
    {
        "group_code": "GRP-SMBC-MIL-01",
        "roster": 18,
        "first_generated": 0,
        "pin_count": 7,
        # Register PINs kept from the walkthrough-04 register screenshot.
        "pins": {1: "0182", 2: "0235", 3: "0417", 4: "0533", 5: "0678"},
        "languages": ["samburu", "samburu", "sw"],
        "hand": {},
    },
    {
        "group_code": "GRP-SMBC-HUSB-01",
        "roster": 17,
        "first_generated": 0,
        "pin_count": 6,
        "languages": ["samburu", "sw"],
        "hand": {},
    },
    {
        "group_code": "GRP-SGTM-MIL-01",
        "roster": 16,
        "first_generated": 0,
        "pin_count": 6,
        "languages": ["samburu", "sw", "turkana"],
        "hand": {},
    },
    {
        "group_code": "GRP-ANGN-HUSB-01",
        "roster": 15,
        "first_generated": 0,
        "pin_count": 5,
        "languages": ["samburu", "sw"],
        "hand": {},
    },
    {
        "group_code": "GRP-BARG-MIL-01",
        "roster": 19,
        "first_generated": 0,
        "pin_count": 5,
        "languages": ["samburu", "turkana"],
        "hand": {},
    },
    {
        "group_code": "GRP-BARG-HUSB-01",
        "roster": 14,
        "first_generated": 0,
        "pin_count": 5,
        "languages": ["samburu", "sw"],
        "hand": {},
    },
    {
        "group_code": "GRP-ARCP-MIL-01",
        "roster": 13,
        "first_generated": 0,
        "pin_count": 5,
        "languages": ["samburu", "sw"],
        "hand": {},
    },
    # Archived rotation — historical roster stays for the delivery record.
    {
        "group_code": "GRP-SMBC-PBW-01",
        "roster": 20,
        "first_generated": 0,
        "pin_count": 0,
        "languages": ["samburu", "sw"],
        "hand": {},
    },
]

# audience per plan group (name pool selection); mirrors the cohort rows.
_GROUP_AUDIENCE = {
    "GRP-SMBC-PBW-01": "PBW",
    "GRP-SMBC-PBW-03": "PBW",
    "GRP-SGTM-PBW-01": "PBW",
    "GRP-ANGN-PBW-02": "PBW",
    "GRP-ARCP-PBW-01": "PBW",
    "GRP-SMBC-MIL-01": "MIL",
    "GRP-SGTM-MIL-01": "MIL",
    "GRP-BARG-MIL-01": "MIL",
    "GRP-ARCP-MIL-01": "MIL",
    "GRP-SMBC-HUSB-01": "HUSBAND",
    "GRP-ANGN-HUSB-01": "HUSBAND",
    "GRP-BARG-HUSB-01": "HUSBAND",
}


def _iter_participants() -> Iterator[dict]:
    for plan in _PARTICIPANT_PLANS:
        audience = _GROUP_AUDIENCE[plan["group_code"]]
        for n in range(1, plan["roster"] + 1):
            code = f"{plan['group_code']}-P{n:02d}"
            if n in plan["hand"]:
                language, is_active, opt_in, consented_on = plan["hand"][n]
            else:
                language = plan["languages"][n % len(plan["languages"])]
                is_active = n % 17 != 0
                opt_in = n % 10 in (2, 5, 9)
                consented_on = f"2026-12-{14 + (n % 12):02d}" if opt_in else None
            pin = None
            if n <= plan.get("pin_count", 0):
                pin = plan.get("pins", {}).get(n) or _demo_pin(n)
            yield {
                "participant_code": code,
                "group_code": plan["group_code"],
                "display_name": _demo_name(audience, n),
                "preferred_language": language,
                "active": is_active,
                "ivr_opt_in": opt_in,
                "consented_on": consented_on,
                "pin": pin,
            }



# ------------------------------------------------------- sessions + attendance
# Typed projection rows an online sync would have produced: completed
# modules behind each cohort's target (the target itself in progress),
# roll-call attendance for the group sessions, individual household
# sessions for the PBW rotations. Deterministic uuids keep the seed
# idempotent ("seed-…" keys never collide with real device uuids).

_FAC_BY_GROUP = {
    group: fac for fac, group, _vf, _vt, current, _note in _ASSIGNMENTS if current
}
_DEV_BY_FAC = {row[0]: row[4] for row in _FACILITATORS}


def _module_seq(audience: str, target: str | None) -> list[str]:
    prefix = {"MIL": "MIL", "HUSBAND": "HUSB", "PBW": "PBW"}[audience]
    if not target or not target.startswith(prefix):
        return []
    try:
        last = int(target[len(prefix):])
    except ValueError:
        return []
    return [f"{prefix}{i:02d}" for i in range(1, last + 1)]


def _session_dates(count: int) -> list[str]:
    """Dates anchored 7 days before the demo as-of, 28 days apart."""
    anchor = (DEMO_AS_OF + timedelta(hours=3)).date()  # EAT calendar day
    return [
        (anchor - timedelta(days=7 + 28 * (count - 1 - i))).isoformat()
        for i in range(count)
    ]


def _iter_group_sessions() -> Iterator[dict]:
    """Group sessions (MIL + HUSBAND active cohorts)."""
    for row in _COHORTS:
        group, _com, audience, _name, _start, target, _sched, _roster, active = row
        if audience == "PBW" or not active:
            continue
        modules = _module_seq(audience, target)
        if not modules:
            continue
        fac = _FAC_BY_GROUP.get(group)
        dates = _session_dates(len(modules))
        for idx, (module_id, day) in enumerate(zip(modules, dates, strict=True)):
            finished = idx < len(modules) - 1
            yield {
                "session_uuid": f"seed-{group}-{module_id}",
                "tablet_device_id": _DEV_BY_FAC.get(fac),
                "device_profile": "FACILITATOR",
                "delivery_mode": "GROUP",
                "audience_track": audience,
                "module_id": module_id,
                "facilitator_code": fac,
                "group_cohort_id": group,
                "session_date_local": day,
                "finished": finished,
                "guests": (idx * 3 + len(group)) % 3,
            }


def _iter_household_sessions() -> Iterator[dict]:
    """Individual PBW sessions: first modules for the first active rows."""
    active_plans = {p["group_code"] for p in _PARTICIPANT_PLANS}
    for row in _COHORTS:
        group, _com, audience, _name, _start, target, _sched, _r, is_active = row
        if audience != "PBW" or not is_active or group not in active_plans:
            continue
        roster = [
            p for p in _iter_participants() if p["group_code"] == group and p["active"]
        ][:6]
        modules = _module_seq("PBW", target)[:3]
        fac = _FAC_BY_GROUP.get(group)
        dates = _session_dates(len(modules))
        for p in roster:
            for module_id, day in zip(modules, dates, strict=True):
                n = int(p["participant_code"].rsplit("-P", 1)[1])
                yield {
                    "session_uuid": f"seed-{group}-{module_id}-P{n:02d}",
                    "tablet_device_id": None,
                    "device_profile": "HOUSEHOLD",
                    "delivery_mode": "HOUSEHOLD",
                    "audience_track": "PBW",
                    "module_id": module_id,
                    "facilitator_code": fac,
                    "group_cohort_id": group,
                    "participant_user_id": n,
                    "session_date_local": day,
                    "finished": True,
                    "guests": 0,
                    "roster_n": n,
                }


def _iter_attendance() -> Iterator[dict]:
    """Roll-call rows for every group session (present ~85%, deterministic)."""
    for s in _iter_group_sessions():
        group = s["group_cohort_id"]
        for p in _iter_participants():
            if p["group_code"] != group:
                continue
            n = int(p["participant_code"].rsplit("-P", 1)[1])
            present = (n * 7 + int(s["module_id"][-2:])) % 100 < 85
            yield {
                "attendance_uuid": f"seed-att-{group}-{s['module_id']}-P{n:02d}",
                "session_uuid": s["session_uuid"],
                "tablet_device_id": s["tablet_device_id"],
                "group_cohort_id": group,
                "participant_code": p["participant_code"],
                "display_label": f"Participant {n:02d}",
                "present": present,
                "pin_display": p["pin"],
                "ivr_linked": bool(p["ivr_opt_in"] and present),
                "ivr_mobile_masked": f"07\u2022\u2022 \u2022\u2022\u2022{100 + n % 900:03d}",
                "ivr_link_consent": p["ivr_opt_in"],
                "recorded_at": f"{s['session_date_local']} 10:0{n % 10}:12",
            }


# --------------------------------------------------------------------- alerts

# 8 operational alerts mirroring the frontend stories (alerts.ts): the hub
# spare's staleness and failed commit, the C-004 lost-ACK, the never-connected
# H-010, the out-of-date H-004 package, the low-attendance sample, the IVR
# missing-consent hold and the quarantined duplicate event. Owners are staff
# roles — never personal names. Timestamps are EAT (+03:00) demo facts.
_ALERTS = [
    dict(
        alert_code="ALT-001",
        severity="critical",
        alert_type="Device overdue for sync",
        title="Hub spare overdue for sync — 38 days without a successful sync",
        affected_kind="device",
        affected_ref="TAB-SMB-C-010",
        recommended_action=(
            "Retry safely from the device sync screen and inspect the stored error "
            "reason; keep technical ticket INC-2026-023 open until a clean batch "
            "completes. Do not treat offline as lost."
        ),
        status="open",
        owner="Admin lead",
        occurrences=2,
        first="2026-11-20T18:02:00+03:00",
        latest="2026-12-28T08:00:00+03:00",
    ),
    dict(
        alert_code="ALT-002",
        severity="critical",
        alert_type="Repeated sync failure",
        title="Batch B-0902 failed the server-side commit (E-SRV-UNAVAILABLE)",
        affected_kind="device",
        affected_ref="TAB-SMB-C-010",
        recommended_action=(
            "Retry with exponential backoff from the device sync screen; the device "
            "retains all 128 queued records locally until a clean batch commits."
        ),
        status="open",
        owner="Admin lead",
        occurrences=1,
        first="2026-11-20T18:02:00+03:00",
        latest="2026-11-20T18:02:00+03:00",
    ),
    dict(
        alert_code="ALT-003",
        severity="warning",
        alert_type="Device overdue for sync",
        title="Facilitator tablet overdue — lost commit acknowledgement (10 days)",
        affected_kind="device",
        affected_ref="TAB-SMB-C-004",
        recommended_action=(
            "Contact the assigned field lead (FAC-009 is covering FAC-004's approved "
            "leave); on next connectivity the device syncs its queued records. Do "
            "not reassign the tablet yet."
        ),
        status="open",
        owner="Field lead",
        occurrences=2,
        first="2026-12-21T08:15:00+03:00",
        latest="2026-12-28T08:15:00+03:00",
    ),
    dict(
        alert_code="ALT-004",
        severity="warning",
        alert_type="Device overdue for sync",
        title="Household tablet has never connected since registration (22 Dec)",
        affected_kind="device",
        affected_ref="TAB-SMB-H-010",
        recommended_action=(
            "Verify deployment and custodian at the next exchange visit; confirm "
            "the device powers on and queue the first sync."
        ),
        status="open",
        owner="Field lead",
        occurrences=1,
        first="2026-12-28T08:00:00+03:00",
        latest="2026-12-28T08:00:00+03:00",
    ),
    dict(
        alert_code="ALT-005",
        severity="warning",
        alert_type="Content / roster out of date",
        title="Assigned release v1.2.0 not installed — v1.1.0 with checksum mismatch",
        affected_kind="device",
        affected_ref="TAB-SMB-H-004",
        recommended_action=(
            "Check the installed version, storage and app version on the tablet; "
            "confirm the PBW05 v1.2.0 manifest/checksum and re-queue the assignment "
            "for the next sync."
        ),
        status="open",
        owner="Content lead",
        occurrences=3,
        first="2026-12-10T09:30:00+03:00",
        latest="2026-12-24T09:30:00+03:00",
    ),
    dict(
        alert_code="ALT-006",
        severity="warning",
        alert_type="Attendance / delivery anomaly",
        title="MIL03 session attendance 16/18 — absence reasons not recorded",
        affected_kind="group",
        affected_ref="GRP-SMBC-MIL-01",
        recommended_action=(
            "Ask the facilitator to record absence reasons at the next session and "
            "confirm the two absent members are well. All sessions are received via "
            "TAB-SMB-C-001 — a recorded-data gap, not a sync gap."
        ),
        status="acknowledged",
        owner="Field lead",
        occurrences=1,
        first="2026-12-08T14:00:00+03:00",
        latest="2026-12-08T14:00:00+03:00",
    ),
    dict(
        alert_code="ALT-007",
        severity="critical",
        alert_type="IVR exception",
        title="IVR dispatch hold — missing consent record for GRP-SGTM-MIL-01-P16",
        affected_kind="ivr",
        affected_ref="IVR-MIL01-SAM-01",
        recommended_action=(
            "Hold the dispatch and reconcile the IVR consent record (captured "
            "offline 23 Dec, not yet synced); send only once the consent event is "
            "received or the recipient is removed from the list."
        ),
        status="acknowledged",
        owner="IVR lead",
        occurrences=1,
        first="2026-12-23T07:30:00+03:00",
        latest="2026-12-28T07:30:00+03:00",
    ),
    dict(
        alert_code="ALT-008",
        severity="critical",
        alert_type="Data quality & security",
        title="Duplicate conflicting event ID quarantined (completion true vs false)",
        affected_kind="data_quality",
        affected_ref="EVT-20261219-0042",
        recommended_action=(
            "Quarantine both conflicting copies of EVT-20261219-0042 and investigate "
            "the source device (TAB-SMB-H-002); keep them out of aggregates until "
            "reconciled."
        ),
        status="open",
        owner="Admin lead",
        occurrences=2,
        first="2026-12-19T11:20:00+03:00",
        latest="2026-12-23T11:22:00+03:00",
    ),
]


SEED_TABLES: dict[str, type] = {
    "communities": Community,
    "cohorts": Cohort,
    "tablet_devices": TabletDevice,
    "facilitators": Facilitator,
    "facilitator_assignments": FacilitatorAssignment,
    "participants": Participant,
    "session_records": SessionRecord,
    "attendance_records": AttendanceRecord,
    "alert_records": AlertRecord,
}


async def seed_programme(session: AsyncSession) -> dict[str, int]:
    """INSERT-only, natural-key idempotent seed.

    Commits the transaction and returns per-table inserted counts. Existing
    rows are never updated (see the module docstring for re-run semantics).
    """
    inserted: dict[str, int] = {name: 0 for name in SEED_TABLES}

    # 1) communities ---------------------------------------------------------
    existing = set(await session.scalars(select(Community.community_code)))
    for c in _COMMUNITIES:
        if c["community_code"] in existing:
            continue
        session.add(
            Community(
                community_code=c["community_code"],
                display_name=c["display_name"],
                county=c["county"],
                subcounty=c["subcounty"],
                ward=c["ward"],
                default_language=c["default_language"],
                notes=c["notes"],
                active=True,
                created_at_utc=_eat(f"{c['registered_on']}T09:00:00+03:00"),
            )
        )
        inserted["communities"] += 1
    await session.flush()
    community_ids = dict(
        (await session.execute(select(Community.community_code, Community.id))).all()
    )

    # 2) cohorts -------------------------------------------------------------
    existing = set(await session.scalars(select(Cohort.group_code)))
    for (
        group_code,
        community,
        audience,
        name,
        start,
        module,
        schedule,
        roster,
        is_active,
    ) in _COHORTS:
        if group_code in existing:
            continue
        session.add(
            Cohort(
                group_code=group_code,
                community_id=community_ids[community],
                audience=audience,
                cohort_name=name,
                start_date=start,
                target_module=module,
                meeting_schedule=schedule,
                roster_size=roster,
                active=is_active,
            )
        )
        inserted["cohorts"] += 1
    await session.flush()
    cohort_ids = dict((await session.execute(select(Cohort.group_code, Cohort.id))).all())

    # 3) tablet devices ------------------------------------------------------
    existing = set(await session.scalars(select(TabletDevice.tablet_device_id)))
    for d in _DEVICES:
        if d["id"] in existing:
            continue
        synced = d["sync"] is not None
        last_sync = _at(*d["sync"]) if synced else None
        last_attempt = _at(*d["attempt"]) if d.get("attempt") else last_sync
        session.add(
            TabletDevice(
                tablet_device_id=d["id"],
                device_profile=d["profile"],
                asset_tag=d["asset"],
                community_id=community_ids[d["community"]],
                custodian_code=d["custodian"],
                group_cohort_id=d["group"],
                apk_version=APP_VERSION if synced else None,
                active_package_version=(
                    (d.get("installed") or ASSIGNED_CONTENT_RELEASE) if synced else None
                ),
                roster_version=(
                    (d.get("roster") or CURRENT_ROSTER_VERSION) if synced else None
                ),
                revoked=False,
                provisioned_at_utc=_eat(f"{d.get('registered', '2026-09-15')}T09:00:00+03:00"),
                last_sync_at_utc=last_sync,
                last_seen_at_utc=last_attempt,
                last_queue_rows=d["queue"],
                battery_pct=d["battery"],
                storage_free_gb=(
                    round(d["storage"]) if d["storage"] is not None else None
                ),
            )
        )
        inserted["tablet_devices"] += 1
    await session.flush()

    # 4) facilitators --------------------------------------------------------
    existing = set(await session.scalars(select(Facilitator.facilitator_code)))
    for code, name, languages, status, device, provisioning, login_code in _FACILITATORS:
        if code in existing:
            continue
        session.add(
            Facilitator(
                facilitator_code=code,
                display_name=name,
                email=None,
                languages=languages,
                status=status,
                device_id=device,
                login_provisioning=provisioning,
                login_code=login_code,
            )
        )
        inserted["facilitators"] += 1
    await session.flush()
    facilitator_ids = dict(
        (await session.execute(select(Facilitator.facilitator_code, Facilitator.id))).all()
    )

    # 5) assignment history (natural key: facilitator + cohort + valid_from) --
    existing = {
        (row[0], row[1], row[2])
        for row in (
            await session.execute(
                select(
                    FacilitatorAssignment.facilitator_id,
                    FacilitatorAssignment.cohort_id,
                    FacilitatorAssignment.valid_from,
                )
            )
        ).all()
    }
    for fac, group, valid_from, valid_to, is_current, note in _ASSIGNMENTS:
        key = (facilitator_ids[fac], cohort_ids[group], valid_from)
        if key in existing:
            continue
        session.add(
            FacilitatorAssignment(
                facilitator_id=key[0],
                cohort_id=key[1],
                valid_from=valid_from,
                valid_to=valid_to,
                is_current=is_current,
                note=note,
            )
        )
        inserted["facilitator_assignments"] += 1

    # 6) participants --------------------------------------------------------
    existing = set(await session.scalars(select(Participant.participant_code)))
    salt = get_settings().msisdn_hash_salt
    for p in _iter_participants():
        if p["participant_code"] in existing:
            continue
        session.add(
            Participant(
                participant_code=p["participant_code"],
                cohort_id=cohort_ids[p["group_code"]],
                display_name=p["display_name"],
                preferred_language=p["preferred_language"],
                active=p["active"],
                ivr_opt_in=p["ivr_opt_in"],
                ivr_consent_at_utc=(
                    _eat(f"{p['consented_on']}T10:00:00+03:00")
                    if p["consented_on"]
                    else None
                ),
                pin_display=p["pin"],
                # Synthetic stand-in hash — no real phone numbers exist by construction.
                msisdn_hash=(
                    hashlib.sha256(f"{salt}:{p['participant_code']}".encode()).hexdigest()
                    if p["ivr_opt_in"]
                    else None
                ),
                created_at_utc=_eat("2026-12-12T09:00:00+03:00"),
            )
        )
        inserted["participants"] += 1
    await session.flush()

    # 6b) session projections + roll-call attendance ----------------------
    existing_sessions = set(
        await session.scalars(select(SessionRecord.session_uuid))
    )
    group_session_rows = list(_iter_group_sessions())
    registered_by_session: dict[str, int] = {}
    att_rows = list(_iter_attendance())
    for a in att_rows:
        if a["present"]:
            registered_by_session[a["session_uuid"]] = (
                registered_by_session.get(a["session_uuid"], 0) + 1
            )
    for s in group_session_rows:
        if s["session_uuid"] in existing_sessions:
            continue
        finished = s["finished"]
        registered = registered_by_session.get(s["session_uuid"], 0)
        session.add(
            SessionRecord(
                session_uuid=s["session_uuid"],
                tablet_device_id=s["tablet_device_id"],
                device_profile=s["device_profile"],
                delivery_mode=s["delivery_mode"],
                audience_track=s["audience_track"],
                module_id=s["module_id"],
                content_version=ASSIGNED_CONTENT_RELEASE,
                facilitator_code=s["facilitator_code"],
                group_cohort_id=s["group_cohort_id"],
                attendees_registered_count=registered,
                attendees_guest_count=s["guests"],
                session_date_local=s["session_date_local"],
                started_at_local=f"{s['session_date_local']} 10:04:12",
                ended_at_local=(
                    f"{s['session_date_local']} 11:{32 + len(s['module_id']) % 20:02d}:05"
                    if finished
                    else None
                ),
                active_duration_sec=2700 + (len(s["module_id"]) * 137) % 1500 if finished else 812,
                paused_duration_sec=240 if finished else None,
                start_monotonic_ms=61_200 + len(s["session_uuid"]),
                boot_sequence_id=2,
                completion_status="COMPLETED" if finished else "IN_PROGRESS",
                recap_video_completed=finished,
                support_requested=False,
                quiz_score_pct=72.0 + (len(s["session_uuid"]) % 240) / 10 if finished else None,
                clock_trust_status="TRUSTED",
                server_verified_utc=_eat(
                    f"{s['session_date_local']}T08:45:00+03:00"
                )
                + timedelta(days=1),
            )
        )
        inserted["session_records"] += 1
    for s in _iter_household_sessions():
        if s["session_uuid"] in existing_sessions:
            continue
        session.add(
            SessionRecord(
                session_uuid=s["session_uuid"],
                tablet_device_id=s["tablet_device_id"],
                device_profile=s["device_profile"],
                delivery_mode=s["delivery_mode"],
                audience_track=s["audience_track"],
                module_id=s["module_id"],
                content_version=ASSIGNED_CONTENT_RELEASE,
                facilitator_code=s["facilitator_code"],
                group_cohort_id=s["group_cohort_id"],
                participant_user_id=s["participant_user_id"],
                attendees_registered_count=1,
                attendees_guest_count=0,
                session_date_local=s["session_date_local"],
                started_at_local=f"{s['session_date_local']} 15:12:40",
                ended_at_local=f"{s['session_date_local']} 15:47:02",
                active_duration_sec=1800 + (s["roster_n"] * 97) % 900,
                paused_duration_sec=180,
                start_monotonic_ms=45_000 + s["roster_n"] * 131,
                boot_sequence_id=1,
                completion_status="COMPLETED",
                recap_video_completed=True,
                support_requested=False,
                quiz_score_pct=70.0 + (s["roster_n"] * 37 % 250) / 10,
                clock_trust_status="TRUSTED",
                server_verified_utc=_eat(
                    f"{s['session_date_local']}T09:30:00+03:00"
                )
                + timedelta(days=1),
            )
        )
        inserted["session_records"] += 1
    existing_attendance = set(
        await session.scalars(select(AttendanceRecord.attendance_uuid))
    )
    for a in att_rows:
        if a["attendance_uuid"] in existing_attendance:
            continue
        session.add(
            AttendanceRecord(
                attendance_uuid=a["attendance_uuid"],
                session_uuid=a["session_uuid"],
                tablet_device_id=a["tablet_device_id"],
                group_cohort_id=a["group_cohort_id"],
                participant_code=a["participant_code"],
                display_label=a["display_label"],
                present=a["present"],
                pin_display=a["pin_display"],
                ivr_linked=a["ivr_linked"],
                ivr_mobile_masked=a["ivr_mobile_masked"],
                ivr_link_consent=a["ivr_link_consent"],
                recorded_at_local=a["recorded_at"],
                monotonic_ms=12_400 + len(a["attendance_uuid"]),
                boot_sequence_id=2,
                clock_trust_status="TRUSTED",
                server_verified_utc=_eat(
                    f"{a['recorded_at'][:10]}T08:45:00+03:00"
                )
                + timedelta(days=1),
            )
        )
        inserted["attendance_records"] += 1
    await session.flush()

    # 7) alerts --------------------------------------------------------------
    existing = set(await session.scalars(select(AlertRecord.alert_code)))
    for a in _ALERTS:
        if a["alert_code"] in existing:
            continue
        session.add(
            AlertRecord(
                alert_code=a["alert_code"],
                severity=a["severity"],
                alert_type=a["alert_type"],
                title=a["title"],
                affected_kind=a["affected_kind"],
                affected_ref=a["affected_ref"],
                recommended_action=a["recommended_action"],
                status=a["status"],
                owner=a["owner"],
                occurrences=a["occurrences"],
                first_occurred_at_utc=_eat(a["first"]),
                latest_occurred_at_utc=_eat(a["latest"]),
                resolution_note=None,
            )
        )
        inserted["alert_records"] += 1

    await session.commit()
    return inserted


async def _row_counts(session: AsyncSession) -> dict[str, int]:
    return {
        name: int(
            await session.scalar(select(func.count()).select_from(model)) or 0
        )
        for name, model in SEED_TABLES.items()
    }


async def main() -> int:
    async with get_sessionmaker()() as session:
        inserted = await seed_programme(session)
        totals = await _row_counts(session)
    width = max(len(name) for name in SEED_TABLES)
    for name in SEED_TABLES:
        print(
            f"{name:{width}}: {totals[name]:>3} total "
            f"({inserted[name]} inserted this run)"
        )
    print(f"demo as-of anchor: {DEMO_AS_OF.isoformat()} (2026-12-28 18:00 EAT)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
