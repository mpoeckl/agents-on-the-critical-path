"""Kubernetes service-token validation and permission checks from sections 9.2 and 9.3."""

import hashlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

import httpx
import jwt

from critical_path.core.errors import ContentFreeError

_AUTHENTICATION_FAILED = "authentication-failed"
_FORBIDDEN = "forbidden"
_MAX_CACHE_SECONDS = 300


@dataclass(frozen=True)
class ServiceIdentity:
    """A TokenReview-validated service account mapped to a unit under section 9.2."""

    unit: str
    namespace: str
    name: str


class ServiceTokenValidator:
    """Validate service account tokens through the Kubernetes TokenReview API."""

    def __init__(
        self,
        *,
        token_review_url: str,
        audience: str,
        service_account_units: Mapping[str, str],
        client: httpx.Client | None = None,
        cache_seconds: int = _MAX_CACHE_SECONDS,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Configure audience-bound TokenReview and positive caching under section 9.2."""
        if not token_review_url or not audience:
            raise ValueError("TokenReview URL and audience are required")
        if cache_seconds <= 0:
            raise ValueError("Cache duration must be positive")
        self._token_review_url = token_review_url
        self._audience = audience
        self._service_account_units = MappingProxyType(dict(service_account_units))
        self._client = client or httpx.Client(timeout=5, follow_redirects=False)
        self._cache_seconds = min(cache_seconds, _MAX_CACHE_SECONDS)
        self._now = now or (lambda: datetime.now(UTC))
        self._cache: dict[str, tuple[ServiceIdentity, datetime]] = {}

    def validate(self, token: str) -> ServiceIdentity:
        """Review a token and cache positive results by token hash only."""
        if not isinstance(token, str) or not token:
            raise ContentFreeError(_AUTHENTICATION_FAILED)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = self._current_time()
        cached = self._cache.get(token_hash)
        if cached is not None:
            identity, expires_at = cached
            if now < expires_at:
                return identity
            del self._cache[token_hash]

        token_expiry = self._token_expiry(token)
        if token_expiry <= now:
            raise ContentFreeError(_AUTHENTICATION_FAILED)
        identity = self._review(token)
        if token_expiry <= self._current_time():
            raise ContentFreeError(_AUTHENTICATION_FAILED)
        current_time = self._current_time()
        expires_at = min(
            current_time + timedelta(seconds=self._cache_seconds),
            token_expiry,
        )
        self._cache = {
            cached_hash: cache_entry
            for cached_hash, cache_entry in self._cache.items()
            if cache_entry[1] > current_time
        }
        self._cache[token_hash] = (identity, expires_at)
        return identity

    def _review(self, token: str) -> ServiceIdentity:
        try:
            response = self._client.post(
                self._token_review_url,
                json={
                    "apiVersion": "authentication.k8s.io/v1",
                    "kind": "TokenReview",
                    "spec": {"token": token, "audiences": [self._audience]},
                },
            )
            response.raise_for_status()
            payload: Any = response.json()
            status = payload.get("status") if isinstance(payload, dict) else None
            user = status.get("user") if isinstance(status, dict) else None
            username = user.get("username") if isinstance(user, dict) else None
            audiences = status.get("audiences") if isinstance(status, dict) else None
        except (httpx.HTTPError, ValueError, TypeError):
            raise ContentFreeError(_AUTHENTICATION_FAILED) from None

        if (
            not isinstance(status, dict)
            or status.get("authenticated") is not True
            or not isinstance(username, str)
            or not isinstance(audiences, list)
            or self._audience not in audiences
        ):
            raise ContentFreeError(_AUTHENTICATION_FAILED)

        prefix = "system:serviceaccount:"
        if not username.startswith(prefix):
            raise ContentFreeError(_AUTHENTICATION_FAILED)
        account = username[len(prefix) :].split(":")
        if len(account) != 2 or not all(account):
            raise ContentFreeError(_AUTHENTICATION_FAILED)
        namespace, name = account
        unit = self._service_account_units.get(username)
        if unit is None:
            raise ContentFreeError(_AUTHENTICATION_FAILED)
        return ServiceIdentity(unit=unit, namespace=namespace, name=name)

    @staticmethod
    def _token_expiry(token: str) -> datetime:
        """Read only the expiry bound needed to cap the TokenReview cache."""
        try:
            claims: Any = jwt.decode(
                token,
                options={
                    "verify_signature": False,
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iss": False,
                    "verify_aud": False,
                },
            )
            expiry = claims.get("exp") if isinstance(claims, dict) else None
            if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
                raise ValueError
            return datetime.fromtimestamp(expiry, UTC)
        except (jwt.PyJWTError, OverflowError, TypeError, ValueError):
            raise ContentFreeError(_AUTHENTICATION_FAILED) from None

    def _current_time(self) -> datetime:
        current = self._now()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("Clock must return a timezone-aware datetime")
        return current.astimezone(UTC)


class PermissionMatrix:
    """Allow only the operations assigned to each service account unit."""

    def __init__(self, permissions: Mapping[str, Iterable[str]]) -> None:
        """Freeze the service-specific permission matrix from section 9.3."""
        self._permissions = MappingProxyType(
            {unit: frozenset(operations) for unit, operations in permissions.items()}
        )

    def authorise(self, unit: str, operation: str) -> None:
        """Refuse any operation not explicitly listed for the unit under section 9.3."""
        if operation not in self._permissions.get(unit, frozenset()):
            raise ContentFreeError(_FORBIDDEN)
