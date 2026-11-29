"""How a stored time is read: a time the database gives back with no zone is UTC.

Every time column is written in UTC, and the database gives it back without
its zone. A reader that turns a stored time into a zoned one, to write it as
ISO 8601 or as an epoch, asks :func:`stored_time_utc`.
"""

from __future__ import annotations

from datetime import UTC, datetime


def stored_time_utc(value: datetime) -> datetime:
    """Read a stored time as the zoned time it is.

    Args:
        value: A time as the database gave it back.

    Returns:
        The time in UTC when it names no zone; the time itself, unchanged,
        when it names one.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value
