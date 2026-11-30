from datetime import UTC, datetime, timedelta

import pytest
from critical_path.core.clock import ManualClock, parse_utc_timestamp, utc_timestamp


def test_timestamp_format_and_parse() -> None:
    value = datetime(2026, 3, 4, 5, 6, 7, 891234, tzinfo=UTC)
    text = utc_timestamp(value)

    assert text == "2026-03-04T05:06:07.891Z"
    assert parse_utc_timestamp(text) == datetime(2026, 3, 4, 5, 6, 7, 891000, tzinfo=UTC)


def test_naive_datetimes_are_refused() -> None:
    value = datetime(2026, 3, 4)

    with pytest.raises(ValueError):
        utc_timestamp(value)
    with pytest.raises(ValueError):
        ManualClock(value)


def test_manual_clock_advance() -> None:
    clock = ManualClock(datetime(2026, 3, 4, tzinfo=UTC))
    clock.advance(timedelta(seconds=2))

    assert clock.now() == datetime(2026, 3, 4, 0, 0, 2, tzinfo=UTC)
