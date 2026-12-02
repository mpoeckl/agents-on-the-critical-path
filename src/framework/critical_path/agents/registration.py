"""Decision-service run registration client under sections 4.4 and 10.7."""

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import is_outcome_code
from critical_path.security.in_cluster import ProjectedTokenAuth


class RunRegistrationClient:
    """Open and operate runs through decision-service under section 10.7."""

    def __init__(
        self,
        base_url: str,
        token_path: str | Path,
        *,
        ca_path: str | Path | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        """Require HTTPS and configure the internal transport under section 9.5."""
        parts = urlsplit(base_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "Run registration URL must be HTTPS without credentials, query or fragment"
            )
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

    def open_run(
        self,
        *,
        case_id: str,
        decision_type: str,
        workflow: str,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> tuple[str, str]:
        """Open an unlabelled run and return its ID and token under section 4.4."""
        body: dict[str, object] = {
            "caseId": case_id,
            "decisionType": decision_type,
            "workflow": workflow,
        }
        if request_id is not None:
            body["requestId"] = request_id
        result = self._request(
            "POST",
            "/internal/v1/runs",
            body=body,
            headers={"Idempotency-Key": idempotency_key},
        )
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("runId"), str)
            or not isinstance(result.get("runToken"), str)
        ):
            raise ContentFreeError("registration-unavailable")
        return result["runId"], result["runToken"]

    def renew_token(self, run_id: str) -> str:
        """Renew a run token without changing its scope or budgets under section 4.6."""
        result = self._request("POST", f"/internal/v1/runs/{run_id}/token")
        run_token = result.get("runToken") if isinstance(result, dict) else None
        if not isinstance(result, dict) or not isinstance(result.get("runToken"), str):
            raise ContentFreeError("registration-unavailable")
        if not isinstance(run_token, str):
            raise ContentFreeError("registration-unavailable")
        return run_token

    def submit(self, run_id: str, proposal: dict[str, Any]) -> dict[str, Any]:
        """Submit one proposal version under section 4.4."""
        result = self._request("POST", f"/internal/v1/runs/{run_id}/proposals", body=proposal)
        if not isinstance(result, dict):
            raise ContentFreeError("registration-unavailable")
        return result

    def open_requests(self, case_id: str) -> list[dict[str, Any]]:
        """List open run requests for a case under section 10.7."""
        result = self._request("GET", f"/internal/v1/cases/{case_id}/run-requests")
        if not isinstance(result, list) or not all(isinstance(item, dict) for item in result):
            raise ContentFreeError("registration-unavailable")
        return result

    def report_object_changes(self, objects: dict[str, str]) -> int:
        """Report validated object versions under section 10.7."""
        result = self._request("POST", "/internal/v1/object-changes", body={"objects": objects})
        superseded = result.get("superseded") if isinstance(result, dict) else None
        if not isinstance(result, dict) or type(superseded) is not int or superseded < 0:
            raise ContentFreeError("registration-unavailable")
        return superseded

    def report_source_changes(self, sources: dict[str, str | None]) -> int:
        """Report current or withdrawn source versions under section 10.7."""
        result = self._request("POST", "/internal/v1/source-changes", body={"sources": sources})
        superseded = result.get("superseded") if isinstance(result, dict) else None
        if not isinstance(result, dict) or type(superseded) is not int or superseded < 0:
            raise ContentFreeError("registration-unavailable")
        return superseded

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        try:
            response = self._client.request(
                method,
                f"{self._base_url}{path}",
                json=body,
                headers=headers,
                auth=self._auth,
                follow_redirects=False,
            )
        except (httpx.HTTPError, OSError, ValueError, ContentFreeError):
            raise ContentFreeError("registration-unavailable") from None
        if response.status_code >= 500:
            raise ContentFreeError("registration-unavailable")
        if not 200 <= response.status_code < 300:
            raise self._problem(response)
        try:
            return response.json()
        except (ValueError, UnicodeError):
            raise ContentFreeError("registration-unavailable") from None

    @staticmethod
    def _problem(response: httpx.Response) -> ContentFreeError:
        try:
            problem = response.json()
        except (ValueError, UnicodeError):
            raise ContentFreeError("registration-unavailable") from None
        if not isinstance(problem, dict) or not isinstance(problem.get("type"), str):
            raise ContentFreeError("registration-unavailable")
        problem_type = problem["type"]
        for marker in (":problem:", "/problem/"):
            if marker in problem_type:
                problem_type = problem_type.split(marker, 1)[1]
                break
        candidates = [problem_type]
        for separator in ("/", ":"):
            parts = problem_type.split(separator)
            candidates.extend(separator.join(parts[index:]) for index in range(1, len(parts)))
        codes = [candidate for candidate in candidates if is_outcome_code(candidate)]
        if not codes:
            raise ContentFreeError("registration-unavailable")
        return ContentFreeError(max(codes, key=len))
