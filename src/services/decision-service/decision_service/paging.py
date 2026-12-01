"""Cursor paging for stable Decision API lists, section 10.1."""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.errors import ContentFreeError


def filter_digest(filters: dict[str, object], order: str) -> str:
    """Bind a cursor to the filters and stable order of its request, section 10.1."""
    return content_hash({"filters": filters, "order": order})


def encode_cursor(
    last: str,
    digest: str,
    *,
    now: datetime | None = None,
    lifetime: timedelta = timedelta(minutes=15),
) -> str:
    """Encode the last sort key and expiry as canonical base64url JSON, section 10.1."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None or lifetime <= timedelta(0):
        raise ValueError("Invalid cursor expiry")
    payload = {
        "expiresAt": (current.astimezone(UTC) + lifetime).isoformat(timespec="seconds"),
        "filters": digest,
        "last": last,
    }
    return base64.urlsafe_b64encode(canonical_json(payload)).rstrip(b"=").decode("ascii")


def decode_cursor(
    cursor: str,
    digest: str,
    *,
    now: datetime | None = None,
) -> str:
    """Validate cursor encoding, request binding, and expiry under section 10.1."""
    try:
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        if not cursor or any(char not in alphabet for char in cursor):
            raise ValueError
        encoded = cursor.encode("ascii")
        raw = base64.urlsafe_b64decode(encoded + b"=" * (-len(encoded) % 4))
        value: Any = json.loads(raw)
        if (
            not isinstance(value, dict)
            or set(value) != {"expiresAt", "filters", "last"}
            or canonical_json(value) != raw
            or not isinstance(value["expiresAt"], str)
            or value["filters"] != digest
            or not isinstance(value["last"], str)
        ):
            raise ValueError
        expiry = datetime.fromisoformat(value["expiresAt"])
        current = now or datetime.now(UTC)
        if expiry.tzinfo is None or current.tzinfo is None or expiry <= current:
            raise ValueError
        return value["last"]
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        raise ContentFreeError("cursor-expired") from None


def page_size(limit: int) -> int:
    """Enforce the contract's page-size maximum under section 10.1."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ContentFreeError("validation")
    return limit
