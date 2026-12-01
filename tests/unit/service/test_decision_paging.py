"""Cursor validation for section 10.1."""

from datetime import UTC, datetime, timedelta

import pytest
from critical_path.core.errors import ContentFreeError
from decision_service.paging import decode_cursor, encode_cursor, filter_digest, page_size
from decision_service.routes import _type_ref


def test_cursor_is_bound_to_filter_digest_and_expiry() -> None:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    digest = filter_digest({"state": "Open"}, "created_at,case_id")
    cursor = encode_cursor("2026-12-01T00:00:00+00:00|case-1", digest, now=now)

    assert (
        decode_cursor(cursor, digest, now=now + timedelta(minutes=1))
        == "2026-12-01T00:00:00+00:00|case-1"
    )
    with pytest.raises(ContentFreeError, match="cursor-expired"):
        decode_cursor(cursor, filter_digest({"state": "Closed"}, "created_at,case_id"), now=now)
    with pytest.raises(ContentFreeError, match="cursor-expired"):
        decode_cursor(cursor, digest, now=now + timedelta(minutes=16))


@pytest.mark.parametrize("value", ["not-a-cursor", "!!!!", ""])
def test_invalid_cursor_is_refused(value: str) -> None:
    with pytest.raises(ContentFreeError, match="cursor-expired"):
        decode_cursor(value, "sha256:" + "0" * 64)


@pytest.mark.parametrize(("value", "expected"), [(1, 1), (100, 100)])
def test_page_size_boundaries(value: int, expected: int) -> None:
    assert page_size(value) == expected


@pytest.mark.parametrize("value", [0, 101, -1])
def test_page_size_out_of_range_is_validation(value: int) -> None:
    with pytest.raises(ContentFreeError, match="validation"):
        page_size(value)


def test_decision_type_cursor_key_orders_numeric_versions() -> None:
    versions = [{"id": "hello-decision", "version": version} for version in (1, 9, 10, 11)]

    assert sorted(versions, key=_type_ref) == versions
