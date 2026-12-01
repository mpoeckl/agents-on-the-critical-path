"""In-cluster read connector client under sections 9.2, 9.5 and 10.7."""

from pathlib import Path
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
        self._auth = ProjectedTokenAuth(token_path)
        self._client = client or httpx.Client(
            verify=str(ca_path) if ca_path is not None else True,
            timeout=5,
            follow_redirects=False,
            trust_env=False,
        )
        self._owns_client = client is None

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

    def _post(self, operation: str, body: dict[str, object], adapter: TypeAdapter[_T]) -> _T:
        try:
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
