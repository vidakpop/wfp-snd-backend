"""Unit tests for the dead-battery clock-drift reconciliation algorithm (7.2)."""

from datetime import UTC, datetime, timedelta, timezone

from app.core.clock_reconcile import (
    CLOCK_DRIFT_REVIEW,
    RESET_RECONSTRUCTED,
    TRUSTED,
    compute_clock_skew,
    needs_reconciliation,
    verify_record_time,
)

SERVER_RECEIVED = datetime(2027, 1, 5, 12, 0, 0, tzinfo=UTC)


def test_clock_skew_is_server_minus_local():
    local = datetime(2027, 1, 5, 15, 0, 0, tzinfo=timezone(timedelta(hours=3)))  # 12:00Z
    assert compute_clock_skew(SERVER_RECEIVED, local) == 0


def test_clock_skew_flags_large_drift():
    local = datetime(2027, 1, 5, 12, 10, 0, tzinfo=UTC)  # 10 minutes ahead
    assert compute_clock_skew(SERVER_RECEIVED, local) == -600
    assert needs_reconciliation(-600, local) is True


def test_1970_reset_needs_reconciliation_even_with_small_skew():
    local = datetime(1970, 1, 1, 0, 0, 0, tzinfo=UTC)
    skew = compute_clock_skew(SERVER_RECEIVED, local)
    assert needs_reconciliation(skew, local) is True


def test_small_skew_is_trusted():
    local = datetime(2027, 1, 5, 11, 58, 0, tzinfo=UTC)
    assert needs_reconciliation(120, local) is False


def test_same_boot_reconstructs_from_monotonic_delta():
    # Record captured 1000s before the batch on the same boot.
    verified = verify_record_time(
        record_monotonic_ms=9_000_000,
        record_boot_sequence_id=1,
        batch_monotonic_ms=10_000_000,
        batch_boot_sequence_id=1,
        server_received_at_utc=SERVER_RECEIVED,
    )
    assert verified.clock_trust_status == RESET_RECONSTRUCTED
    assert verified.server_verified_utc == SERVER_RECEIVED - timedelta(seconds=1000)


def test_reboot_between_capture_and_sync_flags_review():
    verified = verify_record_time(
        record_monotonic_ms=9_000_000,
        record_boot_sequence_id=0,
        batch_monotonic_ms=10_000_000,
        batch_boot_sequence_id=1,
        server_received_at_utc=SERVER_RECEIVED,
    )
    assert verified.clock_trust_status == CLOCK_DRIFT_REVIEW


def test_trusted_status_constant_exists():
    assert TRUSTED == "TRUSTED"
