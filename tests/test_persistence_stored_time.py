"""The one reading of a stored time: a time the database gives back with no
zone is UTC, and a time that names its zone is returned as it is."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from wfc.persistence import stored_time_utc


def test_a_zoneless_stored_time_reads_as_utc():
    assert stored_time_utc(datetime(2026, 1, 2, 3, 4, 5)) == datetime(
        2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert stored_time_utc(datetime(2026, 1, 2, 3, 4, 5)).isoformat() == (
        "2026-01-02T03:04:05+00:00")


def test_a_time_that_names_its_zone_is_returned_unchanged():
    zoned = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-5)))
    assert stored_time_utc(zoned) is zoned
