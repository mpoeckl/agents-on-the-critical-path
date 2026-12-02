"""App-only partner token validation under sections 9.2, 9.5 and 10.6."""

import time
from dataclasses import dataclass
from threading import Lock
from typing import Any
from urllib.parse import urlparse

import httpx
import jwt
from critical_path.core.errors import ContentFreeError
from critical_path.security.user_tokens import SigningKeySource
from jwt import PyJWK

from partner_exchange.directory import PartnerDirectory


@dataclass(frozen=True)
class PartnerIdentity:
    """Validated partner identity derived from the client application."""

    partition: str
    client_application: str


class PartnerJwksKeySource:
    """Fetch and cache signing keys from the configured partner JWKS endpoint."""

    def __init__(self, url: str, *, client: httpx.Client | None = None) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("Invalid partner JWKS URL")
        self._url = url
        self._client = client or httpx.Client(timeout=5, follow_redirects=False)
        self._keys: dict[str, PyJWK] = {}
        self._expires_at = 0.0
        self._last_refresh = 0.0
        self._refresh_lock = Lock()

    def get_key(self, key_id: str) -> PyJWK | None:
        """Return a trusted key, refreshing expired or unknown keys."""
        with self._refresh_lock:
            now = time.monotonic()
            if now >= self._expires_at or (
                key_id not in self._keys and now - self._last_refresh >= 60
            ):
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
        except Exception:
            raise ContentFreeError("authentication-failed") from None
        self._keys = keys
        self._last_refresh = time.monotonic()
        self._expires_at = self._last_refresh + 3600


class PartnerTokenValidator:
    """Validate app-only tokens and resolve their client application to a partner."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        key_source: SigningKeySource,
        directory: PartnerDirectory,
    ) -> None:
        """Configure signature and partner claim checks under section 10.6."""
        if not issuer or not audience:
            raise ValueError("Invalid partner token configuration")
        self._issuer = issuer
        self._audience = audience
        self._key_source = key_source
        self._directory = directory

    def validate(self, token: str) -> PartnerIdentity:
        """Validate an app-only token without logging its claims or content."""
        try:
            if not token:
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
                options={"require": ["exp", "nbf", "iss", "aud"]},
            )
        except Exception:
            raise ContentFreeError("authentication-failed") from None

        if not isinstance(payload, dict) or payload.get("idtyp") != "app" or "scp" in payload:
            raise ContentFreeError("authentication-failed")
        client_application = payload.get("azp", payload.get("appid"))
        if not isinstance(client_application, str):
            raise ContentFreeError("authentication-failed")
        partition = self._directory.partition_of(client_application)
        if partition is None:
            raise ContentFreeError("forbidden")
        roles = payload.get("roles", [])
        if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
            raise ContentFreeError("authentication-failed")
        if f"Partner.{partition}" not in roles:
            raise ContentFreeError("forbidden")
        return PartnerIdentity(partition, client_application)
