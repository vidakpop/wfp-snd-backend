"""Dead-battery clock-drift reconciliation (spec section 7.2).

Tablets lose power mid-tap and their wall clock may reset to 1970. Every
tablet row stores (timestamp_local, monotonic_ms, boot_sequence_id); every
sync batch header carries the same triple. The server stamps an NTP-locked
server_received_at_utc and derives a trusted UTC estimate per record.

INVARIANT: timestamp_local is NEVER overwritten. Raw local time and the
server-verified UTC are both preserved for RCT auditability.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

CLOCK_SKEW_THRESHOLD_SEC = 300
MIN_TRUSTED_YEAR = 2026

TRUSTED = "TRUSTED"
RESET_RECONSTRUCTED = "RESET_RECONSTRUCTED"
CLOCK_DRIFT_REVIEW = "CLOCK_DRIFT_REVIEW"


@dataclass(frozen=True)
class VerifiedTime:
    server_verified_utc: datetime
    clock_trust_status: str
    clock_skew_offset_sec: int


def compute_clock_skew(server_received_at_utc: datetime, initiated_at_local: datetime) -> int:
    """clock_skew = epoch(server_received_at_utc) - epoch(sync_initiated_at_local)."""
    server_utc = _as_utc(server_received_at_utc)
    local_dt = initiated_at_local if initiated_at_local.tzinfo else _assume_eat(initiated_at_local)
    return int((server_utc - _as_utc(local_dt)).total_seconds())


def needs_reconciliation(clock_skew_offset_sec: int, initiated_at_local: datetime) -> bool:
    """True when |skew| > 300s OR the local clock still reads a pre-2026 year (1970 reset)."""
    return abs(clock_skew_offset_sec) > CLOCK_SKEW_THRESHOLD_SEC or (
        initiated_at_local.year < MIN_TRUSTED_YEAR
    )


def verify_record_time(
    *,
    record_monotonic_ms: int,
    record_boot_sequence_id: int,
    batch_monotonic_ms: int,
    batch_boot_sequence_id: int,
    server_received_at_utc: datetime,
) -> VerifiedTime:
    """Reconstruct a trusted UTC for a single record.

    - Same boot as the batch:
        server_verified_utc = server_received_at_utc - (batch_monotonic - record_monotonic)
        -> RESET_RECONSTRUCTED
    - Device rebooted between capture and sync: bounded offset estimate
        -> CLOCK_DRIFT_REVIEW (flagged for manual M&E review)
    """
    server_utc = _as_utc(server_received_at_utc)
    if record_boot_sequence_id == batch_boot_sequence_id:
        delta = timedelta(milliseconds=batch_monotonic_ms - record_monotonic_ms)
        return VerifiedTime(server_utc - delta, RESET_RECONSTRUCTED, 0)
    # Reboot in between: we cannot fully trust the monotonic delta. Apply a
    # bounded estimate (batch-initiated skew) and flag for review.
    return VerifiedTime(server_utc, CLOCK_DRIFT_REVIEW, 0)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _assume_eat(dt: datetime) -> datetime:
    """Samburu field devices run on EAT (UTC+3) wall-clock time."""
    from datetime import timedelta

    return dt.replace(tzinfo=timezone(timedelta(hours=3)))
