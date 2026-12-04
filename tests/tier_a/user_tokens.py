"""Mint Tier A test identities under sections 5.2, 5.8 and 12.5.

The hello approver uses HelloApprover, the committer HelloCommitter, and the
verification reader Auditor. Each person in a run has a distinct subject, so
the approver is never the requester.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import jwt
from critical_path.security.labels import DataClass

ISSUER = "urn:critical-path:tier-a:test-users"
AUDIENCE = "urn:critical-path:tier-a:decision-api"


def new_subject() -> str:
    """Create a distinct test person identifier under section 5.2."""
    return str(uuid4())


def mint_user_token(
    key_dir: Path,
    *,
    subject: str,
    roles: Sequence[str],
    unit: str,
    clearance: str,
    restrictions: Sequence[str] = (),
    lifetime_seconds: int = 300,
) -> str:
    """Sign a short-lived scoped test user token under sections 9.2 and 12.5."""
    if not 1 <= lifetime_seconds <= 300 or not roles or clearance not in DataClass.__members__:
        raise ValueError("Invalid test user token configuration")
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "oid": subject,
            "roles": list(roles),
            "unit": unit,
            "clearance": clearance,
            "restrictions": list(restrictions),
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(seconds=lifetime_seconds),
        },
        (key_dir / "private.pem").read_bytes(),
        algorithm="RS256",
        headers={"kid": (key_dir / "kid").read_text(encoding="utf-8").strip()},
    )
