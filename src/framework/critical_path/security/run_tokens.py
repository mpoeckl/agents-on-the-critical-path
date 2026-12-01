"""Environment-bound Ed25519 run tokens for the trust model in section 4.6."""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope

_AUDIENCE = "tool-gateway"
_MAX_LIFETIME = timedelta(minutes=10)
_VERSION_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")


class RunTokenKeys(Protocol):
    """Provide an environment's signing and verification keys for section 4.6."""

    @property
    def environment(self) -> str:
        """Return the issuing environment."""

    def signing_key(self) -> tuple[str, Ed25519PrivateKey]:
        """Return the signing key ID and private key."""

    def verification_key(self, key_id: str) -> Ed25519PublicKey | None:
        """Return a verification key trusted by this environment."""


class LocalRunTokenKeys:
    """Provide an inner-loop Ed25519 key as required by section 4.6."""

    def __init__(self, environment: str, key_id: str, private_key: Ed25519PrivateKey) -> None:
        """Bind a private key and key ID to one environment."""
        if not environment or not key_id or not isinstance(private_key, Ed25519PrivateKey):
            raise ValueError("Invalid run token key configuration")
        self.environment = environment
        self._key_id = key_id
        self._private_key = private_key

    @classmethod
    def generate(cls, environment: str, key_id: str) -> "LocalRunTokenKeys":
        """Generate an ephemeral test key for section 4.6."""
        return cls(environment, key_id, Ed25519PrivateKey.generate())

    @classmethod
    def from_pem(cls, environment: str, key_id: str, path: str | Path) -> "LocalRunTokenKeys":
        """Load an Ed25519 private key from the caller's PEM file."""
        key = serialization.load_pem_private_key(Path(path).read_bytes(), None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Invalid run token key configuration")
        return cls(environment, key_id, key)

    def signing_key(self) -> tuple[str, Ed25519PrivateKey]:
        """Return the configured signing key under section 4.6."""
        return self._key_id, self._private_key

    def verification_key(self, key_id: str) -> Ed25519PublicKey | None:
        """Return the public key only for the configured key ID."""
        return self._private_key.public_key() if key_id == self._key_id else None


class PublicRunTokenKeys:
    """Provide only a verification key to the gateway under section 4.6."""

    def __init__(self, environment: str, key_id: str, public_key: Ed25519PublicKey) -> None:
        """Bind a public key to an environment and key ID."""
        if not environment or not key_id or not isinstance(public_key, Ed25519PublicKey):
            raise ValueError("Invalid run token key configuration")
        self.environment = environment
        self._key_id = key_id
        self._public_key = public_key

    @classmethod
    def from_pem(cls, environment: str, key_id: str, path: str | Path) -> "PublicRunTokenKeys":
        """Load an Ed25519 public key for section 4.6."""
        key = serialization.load_pem_public_key(Path(path).read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError("Invalid run token key configuration")
        return cls(environment, key_id, key)

    def signing_key(self) -> tuple[str, Ed25519PrivateKey]:
        """Refuse signing with a verification-only provider."""
        raise ValueError("Signing is not available")

    def verification_key(self, key_id: str) -> Ed25519PublicKey | None:
        """Return the public key only for the configured key ID."""
        return self._public_key if key_id == self._key_id else None


@dataclass(frozen=True)
class RunTokenClaims:
    """Immutable run bindings issued by the decision service under section 4.6."""

    run_id: str
    case_id: str
    decision_type: str
    workflow: str
    agent: str | None
    access_scope: AccessScope


def _validate_claims(claims: RunTokenClaims) -> None:
    if (
        not is_generated_id(claims.run_id, IdPrefix.RUN)
        or not is_generated_id(claims.case_id, IdPrefix.CASE)
        or any(
            not isinstance(ref, str) or _VERSION_REF.fullmatch(ref) is None
            for ref in (claims.decision_type, claims.workflow)
        )
        or (
            claims.agent is not None
            and (not isinstance(claims.agent, str) or _VERSION_REF.fullmatch(claims.agent) is None)
        )
        or not isinstance(claims.access_scope, AccessScope)
    ):
        raise ValueError


def _timestamp(now: datetime | None) -> int:
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError
    return int(current.timestamp())


def issue(
    claims: RunTokenClaims,
    keys: RunTokenKeys,
    *,
    lifetime: timedelta = _MAX_LIFETIME,
    now: datetime | None = None,
) -> str:
    """Issue a short-lived token bound to the run and its scope under section 4.6."""
    try:
        _validate_claims(claims)
        seconds = lifetime.total_seconds()
        if not 1 <= seconds <= _MAX_LIFETIME.total_seconds() or not seconds.is_integer():
            raise ValueError
        issued = _timestamp(now)
        key_id, key = keys.signing_key()
        if not keys.environment or not key_id or not isinstance(key, Ed25519PrivateKey):
            raise ValueError
        scope = claims.access_scope
        return jwt.encode(
            {
                "iss": keys.environment,
                "aud": _AUDIENCE,
                "iat": issued,
                "nbf": issued,
                "exp": issued + int(seconds),
                "jti": str(uuid.uuid4()),
                "runId": claims.run_id,
                "caseId": claims.case_id,
                "decisionType": claims.decision_type,
                "workflow": claims.workflow,
                "agent": claims.agent,
                "scope": {
                    "unit": sorted(scope.organisational_units),
                    "clearance": scope.clearance.name,
                    "restrictions": sorted(scope.held_restrictions),
                },
            },
            key,
            algorithm="EdDSA",
            headers={"kid": key_id},
        )
    except Exception:
        raise ContentFreeError("authentication-failed") from None


def verify(
    token: str,
    keys: RunTokenKeys,
    *,
    now: datetime | None = None,
    leeway: int = 30,
) -> RunTokenClaims:
    """Verify bindings with bounded clock skew and strict expiry under section 4.6."""
    try:
        if type(leeway) is not int or not 0 <= leeway <= 60:
            raise ValueError
        header = jwt.get_unverified_header(token)
        key_id = header.get("kid")
        if header.get("alg") != "EdDSA" or not isinstance(key_id, str) or not key_id:
            raise ValueError
        key = keys.verification_key(key_id)
        if not keys.environment or not isinstance(key, Ed25519PublicKey):
            raise ValueError
        payload: Any = jwt.decode(
            token,
            key,
            algorithms=["EdDSA"],
            issuer=keys.environment,
            audience=_AUDIENCE,
            options={
                "require": ["iss", "aud", "iat", "nbf", "exp", "jti"],
                "verify_iat": False,
                "verify_nbf": False,
                "verify_exp": False,
            },
        )
        current = _timestamp(now)
        iat, nbf, exp = (payload[field] for field in ("iat", "nbf", "exp"))
        if (
            any(type(value) is not int for value in (iat, nbf, exp))
            or iat > current + leeway
            or nbf > current + leeway
            or nbf < iat
            or exp <= current
            or not 1 <= exp - iat <= _MAX_LIFETIME.total_seconds()
            or nbf >= exp
        ):
            raise ValueError
        jti = payload["jti"]
        if not isinstance(jti, str) or str(uuid.UUID(jti)) != jti:
            raise ValueError
        scope = payload["scope"]
        if not isinstance(scope, dict) or set(scope) != {"unit", "clearance", "restrictions"}:
            raise ValueError
        units, restrictions, clearance = scope["unit"], scope["restrictions"], scope["clearance"]
        if (
            not isinstance(units, list)
            or not isinstance(restrictions, list)
            or not all(isinstance(item, str) and item for item in units + restrictions)
            or not isinstance(clearance, str)
            or clearance not in DataClass.__members__
        ):
            raise ValueError
        claims = RunTokenClaims(
            run_id=payload["runId"],
            case_id=payload["caseId"],
            decision_type=payload["decisionType"],
            workflow=payload["workflow"],
            agent=payload["agent"],
            access_scope=AccessScope(
                frozenset(units), DataClass[clearance], frozenset(restrictions)
            ),
        )
        _validate_claims(claims)
        return claims
    except Exception:
        raise ContentFreeError("authentication-failed") from None
