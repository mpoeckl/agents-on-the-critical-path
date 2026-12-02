"""Internal rule gateway clients under sections 4.6, 4.7 and 5.2."""

from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import TypeAdapter, ValidationError

from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import is_outcome_code
from critical_path.security.in_cluster import ProjectedTokenAuth
from critical_path.security.scope import AccessScope


class ToolGatewayClient:
    """Call the rule gateway using an audience-bound service token under section 9.2."""

    def __init__(
        self,
        base_url: str,
        token_path: str | Path,
        *,
        ca_path: str | Path | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        """Require HTTPS and a non-redirecting transport under section 9.5."""
        parts = urlsplit(base_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Gateway URL must be HTTPS without credentials, query or fragment")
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
        """Close only an owned transport under section 10.7."""
        if self._owns_client:
            self._client.close()

    def evaluate(
        self,
        options: list[dict[str, Any]],
        records: list[dict[str, Any]],
        *,
        run_token: str | None = None,
        rule_sets: list[str] | None = None,
    ) -> dict[str, Any]:
        """Evaluate using run or proposal bindings under sections 4.6 and 10.7."""
        body: dict[str, Any] = {"options": options, "records": records}
        if rule_sets is not None:
            body["ruleSets"] = rule_sets
        return self._post("evaluations", body, run_token)

    def rank(
        self,
        options: list[dict[str, Any]],
        records: list[dict[str, Any]],
        *,
        run_token: str,
    ) -> dict[str, Any]:
        """Re-evaluate and rank using the run binding under section 4.7."""
        return self._post("rankings", {"options": options, "records": records}, run_token)

    def validate(self, workflow: str, object_ids: list[str], sender: str) -> dict[str, Any]:
        """Validate candidate references without a run token or scope under section 4.6."""
        if (
            not isinstance(workflow, str)
            or not workflow
            or not isinstance(object_ids, list)
            or not 1 <= len(object_ids) <= 10
            or any(not isinstance(item, str) or not item for item in object_ids)
            or not isinstance(sender, str)
            or not sender.strip()
        ):
            raise ContentFreeError("validation")
        try:
            response = self._client.post(
                f"{self._base_url}/internal/v1/validations",
                json={"workflow": workflow, "objectIds": object_ids, "sender": sender},
                auth=self._auth,
                follow_redirects=False,
            )
        except (httpx.HTTPError, OSError, ValueError, TypeError, ContentFreeError):
            raise ContentFreeError("validation-unavailable") from None
        try:
            if response.status_code == 401:
                raise ContentFreeError("authentication-failed")
            if not 200 <= response.status_code < 300:
                if 400 <= response.status_code < 500:
                    try:
                        problem = response.json()
                        code = _problem_code(
                            problem.get("type") if isinstance(problem, dict) else None
                        )
                    except (ValueError, TypeError):
                        code = "validation-unavailable"
                    raise ContentFreeError(code)
                raise ContentFreeError("validation-unavailable")
            result = TypeAdapter(dict[str, Any]).validate_json(response.content)
            if result.get("valid") is False:
                if set(result) != {"valid", "outcome"} or result["outcome"] not in (
                    "not-found",
                    "sender-refused",
                    "units-differ",
                ):
                    raise ValueError
            elif result.get("valid") is True:
                objects = result.get("objects")
                if (
                    set(result) != {"valid", "objects"}
                    or not isinstance(objects, list)
                    or len(objects) != len(object_ids)
                ):
                    raise ValueError
                units = set()
                for expected, item in zip(object_ids, objects, strict=True):
                    if (
                        not isinstance(item, dict)
                        or set(item) != {"objectId", "version", "organisationalUnit"}
                        or item["objectId"] != expected
                        or not isinstance(item["version"], str)
                        or not item["version"]
                        or not isinstance(item["organisationalUnit"], str)
                        or not item["organisationalUnit"]
                    ):
                        raise ValueError
                    units.add(item["organisationalUnit"])
                if len(units) != 1:
                    raise ValueError
            else:
                raise ValueError
            return result
        except ContentFreeError:
            raise
        except (httpx.HTTPError, OSError, ValueError, TypeError, ValidationError):
            raise ContentFreeError("validation-unavailable") from None

    def invoke(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        run_token: str,
        origin: str | None = None,
    ) -> dict[str, Any]:
        """Invoke a run-bound tool through the gateway under sections 4.6 and 10.7."""
        try:
            body: dict[str, Any] = {"arguments": arguments}
            if origin is not None:
                body["origin"] = origin
            response = self._client.post(
                f"{self._base_url}/internal/v1/tools/{quote(tool, safe='')}",
                json=body,
                headers={"Run-Token": run_token},
                auth=self._auth,
                follow_redirects=False,
            )
        except (httpx.HTTPError, OSError, ValueError, ContentFreeError):
            raise ContentFreeError("tools-unavailable") from None
        if response.status_code == 401:
            raise ContentFreeError("authentication-failed")
        if response.status_code >= 500 or response.status_code < 200:
            raise ContentFreeError("tools-unavailable")
        if response.status_code >= 400:
            try:
                problem = response.json()
                problem_type = problem.get("type") if isinstance(problem, dict) else None
                code = _problem_code(problem_type)
            except (ValueError, TypeError):
                code = "tools-unavailable"
            raise ContentFreeError(code)
        try:
            result = TypeAdapter(dict[str, Any]).validate_json(response.content)
            if (
                set(result) != {"tool", "records", "resultHash"}
                or not isinstance(result["tool"], str)
                or not isinstance(result["records"], list)
                or not isinstance(result["resultHash"], str)
            ):
                raise ValueError
            return result
        except (ValidationError, ValueError, TypeError):
            raise ContentFreeError("tools-unavailable") from None

    def _post(self, operation: str, body: dict[str, Any], run_token: str | None) -> dict[str, Any]:
        try:
            headers = {"Run-Token": run_token} if run_token is not None else {}
            try:
                response = self._client.post(
                    f"{self._base_url}/internal/v1/rules/{operation}",
                    json=body,
                    headers=headers,
                    auth=self._auth,
                    follow_redirects=False,
                )
            except ContentFreeError:
                raise ContentFreeError("rules-unavailable") from None
            if response.status_code in (401, 403) or response.status_code >= 500:
                raise ContentFreeError("rules-unavailable")
            if 400 <= response.status_code < 500:
                try:
                    problem = response.json()
                    problem_type = problem.get("type") if isinstance(problem, dict) else None
                    suffix = ""
                    if isinstance(problem_type, str) and not any(
                        character.isspace() or ord(character) < 32 for character in problem_type
                    ):
                        uri = urlsplit(problem_type)
                        if uri.scheme in {"http", "https", "urn"} and not uri.query:
                            suffix = uri.fragment or uri.path.rsplit("/", 1)[-1]
                            if uri.scheme == "urn" and not uri.fragment:
                                parts = suffix.split(":")
                                suffix = (
                                    ":".join(parts[-2:])
                                    if parts[-2:-1] == ["refused"]
                                    else parts[-1]
                                )
                    code = suffix if is_outcome_code(suffix) else "rules-failed"
                except (ValueError, TypeError):
                    code = "rules-failed"
                raise ContentFreeError(code)
            response.raise_for_status()
            return TypeAdapter(dict[str, Any]).validate_json(response.content)
        except ContentFreeError:
            raise
        except (httpx.HTTPError, ValidationError, OSError, ValueError, TypeError):
            raise ContentFreeError("rules-unavailable") from None


def _problem_code(problem_type: object) -> str:
    if not isinstance(problem_type, str) or any(
        character.isspace() or ord(character) < 32 for character in problem_type
    ):
        return "tools-unavailable"
    uri = urlsplit(problem_type)
    if uri.scheme not in {"http", "https", "urn"} or uri.query:
        return "tools-unavailable"
    suffix = uri.fragment or uri.path.rsplit("/", 1)[-1]
    if uri.scheme == "urn" and not uri.fragment:
        parts = suffix.split(":")
        suffix = ":".join(parts[-2:]) if parts[-2:-1] == ["refused"] else parts[-1]
    return suffix if is_outcome_code(suffix) else "tools-unavailable"


class GatewayRuleEvaluator:
    """Re-check proposal-bound rule releases through the gateway under section 5.2."""

    def __init__(self, client: ToolGatewayClient) -> None:
        """Use the decision service's gateway identity under section 4.6."""
        self._client = client

    def evaluate(
        self, proposal: dict[str, object], options: list[dict[str, object]], scope: AccessScope
    ) -> list[dict[str, object]]:
        """Evaluate current scoped records and preserve proposal order under section 5.2."""
        try:
            versions = proposal["versions"]
            if not isinstance(versions, dict):
                raise ValueError
            rule_sets = versions["ruleSets"]
            if (
                not isinstance(rule_sets, list)
                or not rule_sets
                or any(not isinstance(item, str) or not item for item in rule_sets)
                or len(set(rule_sets)) != len(rule_sets)
            ):
                raise ValueError
            records = TypeAdapter(list[dict[str, Any]]).validate_python(
                proposal.get("currentData", [])
            )
            gateway_records = [
                {
                    "source": record["source_system"],
                    "sourceId": record["source_id"],
                    "sourceVersion": record["source_version"],
                    "retrievedAt": record["retrieved_at"],
                    "fields": record["fields"],
                }
                for record in records
            ]
            gateway_options = [
                {"optionId": option["optionId"], "values": option.get("values", [])}
                for option in options
            ]
        except (KeyError, TypeError, ValueError, ValidationError):
            raise ContentFreeError("rules-failed") from None
        answer = self._client.evaluate(gateway_options, gateway_records, rule_sets=rule_sets)
        try:
            if answer["ruleSets"] != rule_sets:
                raise ValueError
            items = answer["evaluations"]
            if not isinstance(items, list):
                raise ValueError
            evaluations: dict[str, dict[str, object]] = {}
            for item in items:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("optionId"), str)
                    or item["optionId"] in evaluations
                    or type(item.get("feasible")) is not bool
                    or not isinstance(item.get("ruleResults"), list)
                    or not all(isinstance(result, dict) for result in item["ruleResults"])
                ):
                    raise ValueError
                evaluations[item["optionId"]] = {
                    "optionId": item["optionId"],
                    "ruleResults": item["ruleResults"],
                    "feasible": item["feasible"],
                }
            identifiers = [option["optionId"] for option in options]
            if (
                any(not isinstance(item, str) or not item for item in identifiers)
                or len(set(identifiers)) != len(identifiers)
                or set(identifiers) != set(evaluations)
            ):
                raise ValueError
            return [evaluations[str(identifier)] for identifier in identifiers]
        except (KeyError, TypeError, ValueError):
            raise ContentFreeError("rules-unavailable") from None
