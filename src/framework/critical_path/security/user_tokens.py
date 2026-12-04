"""Microsoft Entra access-token validation from sections 9.2 and 10.1."""

import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Any, Protocol

import httpx
import jwt
from jwt import PyJWK

from critical_path.core.errors import ContentFreeError

_AUTHENTICATION_FAILED = "authentication-failed"


class SigningKeySource(Protocol):
    """Provide tenant-trusted signing keys under section 9.2."""

    def get_key(self, key_id: str) -> PyJWK | str | bytes | None:
        """Return a signing key without exposing token content."""


class FileJwksKeySource:
    """Read test issuer signing keys from a local JWKS under section 12.5."""

    def __init__(self, path: Path, *, refresh_seconds: float = 10) -> None:
        """Configure the local key source and unknown-key refresh interval."""
        if refresh_seconds <= 0:
            raise ValueError("Key refresh duration must be positive")
        self._path = path
        self._refresh_seconds = refresh_seconds
        self._keys: dict[str, PyJWK] = {}
        self._last_refresh: float | None = None
        self._file_state: tuple[int, int, int, int] | None = None
        self._lock = Lock()

    def get_key(self, key_id: str) -> PyJWK | None:
        """Return a trusted RSA signing key, refreshing changed or unknown keys."""
        with self._lock:
            try:
                stat = self._path.stat()
                state = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
            except OSError:
                self._keys = {}
                self._file_state = None
                self._last_refresh = time.monotonic()
                return None
            now = time.monotonic()
            if (
                self._last_refresh is None
                or state != self._file_state
                or (key_id not in self._keys and now - self._last_refresh >= self._refresh_seconds)
            ):
                self._refresh(state, now)
            return self._keys.get(key_id)

    def _refresh(self, state: tuple[int, int, int, int], now: float) -> None:
        keys: dict[str, PyJWK] = {}
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
            entries = payload.get("keys") if isinstance(payload, dict) else None
            if not isinstance(entries, list):
                raise ValueError
            for entry in entries:
                if (
                    isinstance(entry, dict)
                    and entry.get("kty") == "RSA"
                    and isinstance(entry.get("kid"), str)
                    and entry["kid"]
                    and entry.get("use", "sig") == "sig"
                    and entry.get("alg", "RS256") == "RS256"
                ):
                    keys[entry["kid"]] = PyJWK.from_dict(entry, algorithm="RS256")
        except (
            OSError,
            UnicodeError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            RecursionError,
            jwt.PyJWTError,
        ):
            keys = {}
        self._keys = keys
        self._file_state = state
        self._last_refresh = now


class TenantJwksKeySource:
    """Fetch and cache Entra signing keys from the tenant under section 9.2."""

    def __init__(
        self,
        tenant_id: str,
        *,
        cache_seconds: float = 3600,
        client: httpx.Client | None = None,
    ) -> None:
        """Initialise a tenant-bound key source from section 9.2."""
        if not tenant_id or "/" in tenant_id or "?" in tenant_id or "#" in tenant_id:
            raise ValueError("Invalid tenant identifier")
        if cache_seconds <= 0:
            raise ValueError("Key cache duration must be positive")
        self._url = f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
        self._cache_seconds = cache_seconds
        self._client = client or httpx.Client(timeout=5, follow_redirects=False)
        self._keys: dict[str, PyJWK] = {}
        self._expires_at = 0.0
        self._last_refresh = 0.0
        self._refresh_lock = Lock()

    def get_key(self, key_id: str) -> PyJWK | None:
        """Return a cached tenant key, refreshing unknown or expired keys."""
        with self._refresh_lock:
            now = time.monotonic()
            expired = now >= self._expires_at
            unknown_and_due = key_id not in self._keys and now - self._last_refresh >= 60
            if expired or unknown_and_due:
                self._refresh()
            return self._keys.get(key_id)

    def _refresh(self) -> None:
        try:
            response = self._client.get(self._url)
            response.raise_for_status()
            payload: Any = response.json()
            entries = payload.get("keys") if isinstance(payload, dict) else None
            if not isinstance(entries, list):
                raise ValueError
            keys: dict[str, PyJWK] = {}
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("kid"), str):
                    keys[entry["kid"]] = PyJWK.from_dict(entry)
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            raise ContentFreeError(_AUTHENTICATION_FAILED) from None
        self._keys = keys
        self._last_refresh = time.monotonic()
        self._expires_at = self._last_refresh + self._cache_seconds


@dataclass(frozen=True)
class UserTokenClaims:
    """Configurable Entra identity and scope claim names from section 10.1."""

    object_id: str = "oid"
    app_roles: str = "roles"
    scope_attributes: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze claim-name configuration."""
        object.__setattr__(
            self,
            "scope_attributes",
            MappingProxyType(dict(self.scope_attributes)),
        )


@dataclass(frozen=True)
class UserIdentity:
    """Validated Entra identity and scope attributes from section 10.1."""

    object_id: str
    app_roles: frozenset[str]
    scope_attributes: Mapping[str, str | tuple[str, ...]]
    expires_at: datetime | None = None


class UserTokenValidator:
    """Validate Entra access tokens for one API audience."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        key_source: SigningKeySource,
        claims: UserTokenClaims | None = None,
        leeway_seconds: int = 30,
    ) -> None:
        """Configure signature and claim checks from sections 9.2 and 10.1."""
        if not issuer or not audience or not 0 <= leeway_seconds <= 60:
            raise ValueError("Invalid token validation configuration")
        self._issuer = issuer
        self._audience = audience
        self._key_source = key_source
        self._claims = claims or UserTokenClaims()
        self._leeway_seconds = leeway_seconds

    def validate(self, token: str) -> UserIdentity:
        """Validate signature, issuer, audience and time claims without logging content."""
        try:
            if not isinstance(token, str) or not token:
                raise ValueError
            header = jwt.get_unverified_header(token)
            key_id = header.get("kid")
            if not isinstance(key_id, str) or not key_id:
                raise ValueError
            key = self._key_source.get_key(key_id)
            if key is None:
                raise ValueError
            payload: Any = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway_seconds,
                options={"require": ["exp", "nbf", "iss", "aud"]},
            )
            return self._identity_from_claims(payload)
        except Exception:
            raise ContentFreeError(_AUTHENTICATION_FAILED) from None

    def _identity_from_claims(self, payload: Any) -> UserIdentity:
        if not isinstance(payload, dict):
            raise ValueError
        object_id = payload.get(self._claims.object_id)
        roles = payload.get(self._claims.app_roles, [])
        if not isinstance(object_id, str) or not object_id:
            raise ValueError
        if not isinstance(roles, list) or not all(isinstance(role, str) and role for role in roles):
            raise ValueError

        attributes: dict[str, str | tuple[str, ...]] = {}
        for attribute, claim_name in self._claims.scope_attributes.items():
            if claim_name not in payload:
                continue
            value = payload[claim_name]
            if isinstance(value, str):
                attributes[attribute] = value
            elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                if not all(isinstance(item, str) for item in value):
                    raise ValueError
                attributes[attribute] = tuple(value)
            else:
                raise ValueError
        return UserIdentity(
            object_id=object_id,
            app_roles=frozenset(roles),
            scope_attributes=MappingProxyType(attributes),
            expires_at=datetime.fromtimestamp(payload["exp"], UTC),
        )
