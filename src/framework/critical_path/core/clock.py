"""UTC clock abstractions and timestamps for framework records."""

import re
from datetime import UTC, datetime, timedelta
from typing import Protocol

_UTC_TIMESTAMP_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


class Clock(Protocol):
    """Provide timezone-aware UTC time for the core package in section 15.4."""

    def now(self) -> datetime:
        """Return timezone-aware UTC time for the core package in section 15.4."""


class SystemClock:
    """Provide system UTC time for the core package in section 15.4."""

    def now(self) -> datetime:
        """Return system UTC time for the core package in section 15.4."""
        return datetime.now(UTC)


class ManualClock:
    """Provide a controllable UTC clock for the core package in section 15.4."""

    def __init__(self, start: datetime) -> None:
        """Initialise a manual UTC clock for the core package in section 15.4."""
        self._now = self._as_utc(start)

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Datetime must be timezone-aware")
        return value.astimezone(UTC)

    def now(self) -> datetime:
        """Return the manual UTC time for the core package in section 15.4."""
        return self._now

    def advance(self, amount: timedelta) -> None:
        """Advance manual UTC time for the core package in section 15.4."""
        self._now += amount

    def set(self, value: datetime) -> None:
        """Set the manual UTC time for the core package in section 15.4."""
        self._now = self._as_utc(value)


def utc_timestamp(value: datetime) -> str:
    """Format aware UTC milliseconds for the core package in section 15.4."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_utc_timestamp(text: str) -> datetime:
    """Parse UTC milliseconds for the core package in section 15.4."""
    if _UTC_TIMESTAMP_PATTERN.fullmatch(text) is None:
        raise ValueError("Invalid UTC timestamp")
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        raise ValueError("Invalid UTC timestamp") from None
