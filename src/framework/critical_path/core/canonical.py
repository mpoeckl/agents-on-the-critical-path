"""Canonical JSON and digests for section 6.5 and implementation note Audit export."""

import re
from collections.abc import Mapping
from hashlib import sha256
from typing import Any, cast

import rfc8785

from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import OutcomeCode

_DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


def canonical_json(value: object) -> bytes:
    """Encode JSON using RFC 8785 for section 6.5 and the Audit export note."""
    try:
        return rfc8785.dumps(cast(Any, value))
    except Exception:
        raise ContentFreeError(OutcomeCode.INVALID_ARGUMENTS) from None


def digest(data: bytes) -> str:
    """Return a SHA-256 digest in the form required by section 6.5."""
    return f"sha256:{sha256(data).hexdigest()}"


def content_hash(value: object) -> str:
    """Hash canonical JSON as required by section 6.5 and the Audit export note."""
    return digest(canonical_json(value))


def proposal_content_hash(version: Mapping[str, object]) -> str:
    """Hash complete proposal content, excluding API-only fields, under sections 5.2 and 10.4."""
    excluded = {"contentHash", "status", "handoff", "reconciliations"}
    return content_hash({key: value for key, value in version.items() if key not in excluded})


def is_digest(value: object) -> bool:
    """Check the digest format required by section 6.5."""
    return isinstance(value, str) and _DIGEST_PATTERN.fullmatch(value) is not None
