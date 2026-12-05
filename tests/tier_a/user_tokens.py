"""Mint Tier A test identities under sections 5.2, 5.8 and 12.5.

The hello approver uses HelloApprover, the committer HelloCommitter, the
verification reader Auditor, and the switch operator SecurityOperations.
Each person in a run has a distinct subject, so the approver is never the requester.
"""

import argparse
import os
import sys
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


def write_user_token(
    *,
    role: str,
    unit: str,
    clearance: str,
    output: Path,
    key_dir: Path,
) -> None:
    """Write a private Tier A test token under sections 9.2 and 12.5."""
    if (
        role
        not in {
            "HelloApprover",
            "HelloCommitter",
            "Auditor",
            "SecurityOperations",
            "UseCaseOwner",
            "RecordsManager",
        }
        or not unit
    ):
        raise ValueError("Invalid test user token configuration")
    token = mint_user_token(
        key_dir,
        subject=new_subject(),
        roles=[role],
        unit=unit,
        clearance=clearance,
    )
    descriptor = os.open(
        output,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o400,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(token)
            stream.write("\n")
    except Exception:
        output.unlink(missing_ok=True)
        raise


def main(arguments: Sequence[str] | None = None) -> int:
    """Mint one scoped token without exposing it under sections 9.2 and 12.5."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True)
    parser.add_argument("--unit", required=True)
    parser.add_argument("--clearance", required=True)
    parser.add_argument("--out", required=True, type=Path)
    supplied = sys.argv[1:] if arguments is None else list(arguments)
    options = parser.parse_args(supplied)
    key_dir = Path(
        os.environ.get("TIER_A_USER_TOKEN_KEY_DIR", "/var/run/secrets/tier-a-user-token-signing")
    )
    try:
        write_user_token(
            role=options.role,
            unit=options.unit,
            clearance=options.clearance,
            output=options.out,
            key_dir=key_dir,
        )
    except (OSError, ValueError):
        print("Token could not be created.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
