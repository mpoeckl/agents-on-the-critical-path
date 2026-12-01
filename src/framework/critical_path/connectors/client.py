"""In-cluster read connector client under sections 9.2, 9.5 and 10.7."""

import math
import time
from pathlib import Path
from threading import Lock
from typing import TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import TypeAdapter, ValidationError

from critical_path.connectors.types import (
    ChangeBatch,
    CommittedChange,
    FeedPosition,
    MatchRule,
    Query,
    ReferenceCheck,
    SourceRecord,
)
from critical_path.core.errors import ContentFreeError
from critical_path.security.in_cluster import ProjectedTokenAuth
from critical_path.security.scope import AccessScope

_T = TypeVar("_T")


class ConnectorClient:
    """Call the read connector with a fresh audience-bound token under section 9.2."""

    def __init__(
        self,
        base_url: str,
        token_path: str | Path,
        *,
        ca_path: str | Path | None = None,
        client: httpx.Client | None = None,
        max_response_bytes: int | None = None,
        deadline: float | None = None,
    ) -> None:
        """Require HTTPS and configure a non-redirecting transport under section 9.5."""
        parts = urlsplit(base_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Connector URL must be HTTPS without credentials, query or fragment")
        self._base_url = base_url.rstrip("/")
        if (max_response_bytes is None) != (deadline is None):
            raise ValueError("Both connector response limits are required")
        if max_response_bytes is not None and (
            type(max_response_bytes) is not int
            or max_response_bytes <= 0
            or deadline is None
            or not math.isfinite(deadline)
        ):
            raise ValueError("Invalid connector response limits")
        self._token_path = token_path
        self._max_response_bytes = max_response_bytes
        self._remaining_response_bytes = max_response_bytes
        self._budget_lock = Lock()
        self._deadline = deadline
        self._auth = ProjectedTokenAuth(token_path)
        self._client = client or httpx.Client(
            verify=str(ca_path) if ca_path is not None else True,
            timeout=5,
            follow_redirects=False,
            trust_env=False,
        )
        self._owns_client = client is None

    def with_limits(self, *, max_response_bytes: int, deadline: float) -> "ConnectorClient":
        """Bound a gateway invocation without changing other connector callers, section 4.6."""
        return ConnectorClient(
            self._base_url,
            self._token_path,
            client=self._client,
            max_response_bytes=max_response_bytes,
            deadline=deadline,
        )

    def close(self) -> None:
        """Close a transport owned by the client under section 10.7."""
        if self._owns_client:
            self._client.close()

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]:
        """Read records within the supplied access scope under section 11.6."""
        return self._post(
            "read",
            {
                "query": query.model_dump(mode="json"),
                "scope": TypeAdapter(AccessScope).dump_python(scope, mode="json"),
            },
            TypeAdapter(list[SourceRecord]),
        )

    def changes(self, since: FeedPosition) -> ChangeBatch:
        """Read a source-versioned change batch under section 11.6."""
        return self._post(
            "changes", {"since": since.model_dump(mode="json")}, TypeAdapter(ChangeBatch)
        )

    def read_back(self, match: MatchRule) -> list[CommittedChange]:
        """Read all matching commit candidates under section 5.4."""
        return self._post(
            "read-back",
            {"match": match.model_dump(mode="json")},
            TypeAdapter(list[CommittedChange]),
        )

    def validate(self, object_ids: list[str], sender: str) -> list[ReferenceCheck]:
        """Validate references and sender without an access scope under section 11.6."""
        if (
            not 1 <= len(object_ids) <= 10
            or any(not item for item in object_ids)
            or not sender.strip()
        ):
            raise ContentFreeError("validation")
        checks = self._post(
            "validate",
            {"objectIds": object_ids, "sender": sender},
            TypeAdapter(list[ReferenceCheck]),
        )
        if [check.object_id for check in checks] != object_ids:
            raise ContentFreeError("source-unavailable")
        return checks

    def _post(self, operation: str, body: dict[str, object], adapter: TypeAdapter[_T]) -> _T:
        try:
            if self._max_response_bytes is not None:
                return self._post_bounded(operation, body, adapter)
            response = self._client.post(
                f"{self._base_url}/internal/v1/connectors/{operation}",
                json=body,
                auth=self._auth,
                follow_redirects=False,
            )
            if response.status_code in (401, 403):
                raise ContentFreeError("source-refused")
            response.raise_for_status()
            return adapter.validate_json(response.content)
        except (httpx.HTTPError, ValidationError, OSError, ValueError):
            raise ContentFreeError("source-unavailable") from None

    def _post_bounded(
        self, operation: str, body: dict[str, object], adapter: TypeAdapter[_T]
    ) -> _T:
        if self._deadline is None or self._max_response_bytes is None:
            raise ContentFreeError("source-unavailable")
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise ContentFreeError("source-unavailable")
        with self._client.stream(
            "POST",
            f"{self._base_url}/internal/v1/connectors/{operation}",
            json=body,
            auth=self._auth,
            follow_redirects=False,
            headers={"Accept-Encoding": "identity"},
            timeout=remaining,
        ) as response:
            if response.status_code in (401, 403):
                raise ContentFreeError("source-refused")
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                raise ContentFreeError("source-unavailable")
            content_length = response.headers.get("content-length")
            if content_length is not None:
                if not content_length.isascii() or not content_length.isdecimal():
                    raise ContentFreeError("source-unavailable")
                with self._budget_lock:
                    if (
                        self._remaining_response_bytes is None
                        or int(content_length) > self._remaining_response_bytes
                    ):
                        raise ContentFreeError("source-unavailable")
            data = bytearray()
            # TestClient may return an already buffered response.
            chunks = (response.content,) if response.is_stream_consumed else response.iter_raw()
            for chunk in chunks:
                if time.monotonic() >= self._deadline:
                    raise ContentFreeError("source-unavailable")
                with self._budget_lock:
                    if (
                        self._remaining_response_bytes is None
                        or len(chunk) > self._remaining_response_bytes
                    ):
                        raise ContentFreeError("source-unavailable")
                    self._remaining_response_bytes -= len(chunk)
                data.extend(chunk)
            if time.monotonic() >= self._deadline:
                raise ContentFreeError("source-unavailable")
            return adapter.validate_json(bytes(data))
