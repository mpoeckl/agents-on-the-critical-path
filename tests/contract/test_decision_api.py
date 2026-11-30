"""Check the Decision API contract against sections 10.1, 10.3 and 10.5."""

import copy
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag, urlparse

import pytest
import yaml
from critical_path.core.errors import ProblemType, problem_details
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate

ROOT = Path(__file__).parents[2]
CONTRACTS = ROOT / "contracts"
API = CONTRACTS / "api/decision-api.openapi.yaml"
ROUTES = {
    "/cases": {"get": ["Any role"]},
    "/cases/{caseId}": {"get": ["Any role"]},
    "/cases/{caseId}/runs": {"post": ["Approver", "Use-case owner", "Escalation owner"]},
    "/cases/{caseId}/closures": {"post": ["Escalation owner"]},
    "/runs/{runId}": {"get": ["Any role"]},
    "/runs/{runId}/trace": {"get": ["Approver", "Auditor", "Operator"]},
    "/decisions": {"get": ["Any role"]},
    "/decisions/{decisionId}": {"get": ["Any role"]},
    "/decisions/{decisionId}/versions/{version}": {
        "get": ["Approver", "Escalation owner", "Auditor"]
    },
    "/decisions/{decisionId}/approvals": {"post": ["Eligible approver"]},
    "/decisions/{decisionId}/consents": {"post": ["Eligible consenting role"]},
    "/decisions/{decisionId}/rejections": {"post": ["Eligible approver"]},
    "/decisions/{decisionId}/handoff": {"get": ["Committer", "Approver"]},
    "/decisions/{decisionId}/reconciliation": {
        "get": ["Committer", "Approver", "Escalation owner", "Auditor"]
    },
    "/decisions/{decisionId}/reconciliation/reasons": {"post": ["Committer"]},
    "/decisions/{decisionId}/reconciliation/dispositions": {
        "post": ["Approver", "Escalation owner for not-verified"]
    },
    "/decisions/{decisionId}/reconciliation/confirmations": {"post": ["Committer"]},
    "/cases/{caseId}/actions": {"get": ["Any role"]},
    "/actions/{actionId}": {"get": ["Any role"]},
    "/evidence/{hash}": {"get": ["Approver for own decisions", "Auditor"]},
    "/log/records": {
        "get": [
            "Auditor",
            "Approver for own decisions",
            "Records manager for retention and legal hold records",
        ]
    },
    "/log/exports": {"post": ["Auditor"]},
    "/log/exports/{exportId}": {"get": ["Auditor"]},
    "/log/verifications/latest": {"get": ["Auditor", "Operator"]},
    "/log/actor-references/{actorRef}": {"get": ["Auditor"], "delete": ["Records manager"]},
    "/log/legal-holds": {"post": ["Records manager"]},
    "/log/legal-holds/{holdId}": {"delete": ["Records manager"]},
    "/decision-types": {"get": ["Any role"]},
    "/decision-types/{id}": {"get": ["Any role"]},
    "/decision-types/{id}/switches": {"put": ["Use-case owner", "Security operations"]},
    "/agents": {"get": ["Use-case owner", "Auditor"]},
    "/rule-sets": {"get": ["Use-case owner", "Auditor"]},
    "/healthz": {"get": ["Platform"]},
    "/readyz": {"get": ["Platform"]},
    "/events": {"get": ["Any role"]},
}
METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}


@pytest.fixture(scope="module")
def api() -> dict[str, Any]:
    return yaml.safe_load(API.read_text(encoding="utf-8"))


def dereference_local(reference: str, api: dict[str, Any]) -> Any:
    """Resolve a component reference in the OpenAPI document."""
    assert reference.startswith("#/")
    result: Any = api
    for token in reference[2:].split("/"):
        result = result[token.replace("~1", "/").replace("~0", "~")]
    return result


def test_openapi_is_valid(api: dict[str, Any]) -> None:
    assert api["openapi"] == "3.1.0"
    assert api["servers"][0]["url"] == "/api/v1"
    # Bundle locally: the validator cannot resolve these URN IDs after following component refs.
    documents = {
        path: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(CONTRACTS.rglob("*.schema.json"))
    }
    identifiers = {value["$id"]: path for path, value in documents.items()}
    names = {path: f"LocalContract{index}" for index, path in enumerate(documents)}

    def bundle(value: Any, source: Path) -> Any:
        if isinstance(value, dict):
            result = {}
            for key, child in value.items():
                if key in {"$id", "$schema"} and source != API:
                    continue
                if key == "$ref":
                    location, fragment = urldefrag(child)
                    if not location and source == API:
                        result[key] = child
                        continue
                    target = (
                        source
                        if not location
                        else identifiers.get(location) or (source.parent / location).resolve()
                    )
                    assert target in names
                    result[key] = f"#/components/schemas/{names[target]}"
                    if fragment:
                        result[key] += f"/{fragment.lstrip('/')}"
                else:
                    result[key] = bundle(child, source)
            return result
        if isinstance(value, list):
            return [bundle(item, source) for item in value]
        return value

    bundled = bundle(copy.deepcopy(api), API)
    for path, schema in documents.items():
        bundled["components"]["schemas"][names[path]] = bundle(schema, path)
    validate(bundled)


def test_all_references_resolve_locally(api: dict[str, Any]) -> None:
    documents: dict[Path, Any] = {API: api}
    for path in CONTRACTS.rglob("*.schema.json"):
        documents[path] = json.loads(path.read_text(encoding="utf-8"))
    identifiers = {value["$id"]: path for path, value in documents.items() if "$id" in value}
    assert len(identifiers) == len(documents) - 1
    visited: set[tuple[Path, str]] = set()

    def walk(value: Any, source: Path) -> None:
        if isinstance(value, dict):
            if "$ref" in value:
                location, fragment = urldefrag(value["$ref"])
                if not location:
                    target = source
                elif location in identifiers:
                    target = identifiers[location]
                else:
                    parsed = urlparse(location)
                    assert not parsed.scheme, f"Remote or unknown reference: {location}"
                    target = (source.parent / unquote(parsed.path)).resolve()
                assert target in documents, f"Unknown contract: {target}"
                key = (target, fragment)
                if key not in visited:
                    visited.add(key)
                    resolved = documents[target]
                    if fragment:
                        assert fragment.startswith("/")
                        for token in fragment[1:].split("/"):
                            token = unquote(token).replace("~1", "/").replace("~0", "~")
                            resolved = resolved[token]
                    walk(resolved, target)
            for child in value.values():
                walk(child, source)
        elif isinstance(value, list):
            for child in value:
                walk(child, source)

    walk(api, API)


def test_route_methods_roles_and_security(api: dict[str, Any]) -> None:
    assert set(api["paths"]) == set(ROUTES)
    assert api["security"] == [{"entra": []}]
    assert api["components"]["securitySchemes"]["entra"]["type"] == "oauth2"
    for path, expected in ROUTES.items():
        path_item = api["paths"][path]
        assert METHODS.intersection(path_item) == set(expected)
        for method, roles in expected.items():
            operation = path_item[method]
            assert operation["x-roles"] == roles
            assert operation.get("security", api["security"]) == (
                [] if path in {"/healthz", "/readyz"} else api["security"]
            )
            effective_servers = operation.get("servers", path_item.get("servers", api["servers"]))
            assert effective_servers == (
                [{"url": "/"}] if path in {"/healthz", "/readyz"} else [{"url": "/api/v1"}]
            )


def test_headers_problem_responses_and_commands(api: dict[str, Any]) -> None:
    for path, path_item in api["paths"].items():
        inherited = [dereference_local(p["$ref"], api) for p in path_item.get("parameters", [])]
        assert any(p["name"] == "X-Correlation-Id" for p in inherited)
        for method in METHODS.intersection(path_item):
            operation = path_item[method]
            parameters = [
                dereference_local(p["$ref"], api) if "$ref" in p else p
                for p in operation.get("parameters", [])
            ]
            headers = {p["name"]: p for p in parameters if p["in"] == "header"}
            if method == "post":
                assert headers["Idempotency-Key"]["required"]
            if method == "post" and path.startswith("/decisions/"):
                assert headers["If-Match"]["required"]
            for status, response in operation["responses"].items():
                resolved = dereference_local(response["$ref"], api)
                assert "X-Correlation-Id" in resolved["headers"]
                if status in {"400", "403", "409", "410", "412", "422", "428", "default"}:
                    assert "application/problem+json" in resolved["content"]
            assert {"400", "403", "409", "410", "412", "422", "428"} <= set(operation["responses"])
    assert "ETag" in api["components"]["responses"]["Decision"]["headers"]
    assert "404" in api["paths"]["/decisions/{decisionId}/handoff"]["get"]["responses"]


@pytest.mark.parametrize(
    ("name", "ref"),
    [
        ("ApprovalRequest", "../decision/approval.schema.json#/$defs/approvalRequest"),
        ("ConsentRequest", "../decision/approval.schema.json#/$defs/approvalRequest"),
        ("RejectionRequest", "../decision/approval.schema.json#/$defs/rejectionRequest"),
        ("ReasonRequest", "../decision/reconciliation.schema.json#/$defs/reasonRequest"),
        ("DispositionRequest", "../decision/reconciliation.schema.json#/$defs/dispositionRequest"),
        (
            "ConfirmationRequest",
            "../decision/reconciliation.schema.json#/$defs/confirmationRequest",
        ),
    ],
)
def test_command_request_schema_refs(api: dict[str, Any], name: str, ref: str) -> None:
    body = api["components"]["requestBodies"][name]
    assert body["required"]
    assert body["content"]["application/json"]["schema"]["$ref"] == ref


def test_resource_response_schema_refs(api: dict[str, Any]) -> None:
    schemas = api["components"]["schemas"]
    for name, path in {
        "Case": "../decision/case.schema.json",
        "Run": "../decision/run.schema.json",
        "Decision": "../decision/decision.schema.json",
        "ProposalVersion": "../decision/proposal-version.schema.json",
        "Handoff": "../decision/handoff.schema.json",
        "Reconciliation": "../decision/reconciliation.schema.json",
        "Action": "../decision/action.schema.json",
        "DecisionType": "../decision/decision-type.schema.json",
        "AuditRecord": "../decision-log/audit-record.schema.json",
        "EvidenceReference": "../decision-log/evidence-reference.schema.json",
        "AuditExport": "../decision-log/audit-export.schema.json",
        "DecisionEvent": "../decision/decision-event.schema.json",
    }.items():
        assert schemas[name]["$ref"] == path
    for route, response in {
        "/cases/{caseId}": "Case",
        "/runs/{runId}": "Run",
        "/decisions/{decisionId}": "Decision",
        "/decisions/{decisionId}/versions/{version}": "ProposalVersion",
        "/decisions/{decisionId}/handoff": "Handoff",
        "/decisions/{decisionId}/reconciliation": "Reconciliation",
        "/actions/{actionId}": "Action",
        "/evidence/{hash}": "Evidence",
        "/log/exports/{exportId}": "AuditExport",
        "/decision-types/{id}": "DecisionType",
    }.items():
        assert api["paths"][route]["get"]["responses"]["200"]["$ref"] == (
            f"#/components/responses/{response}"
        )


def test_export_acceptance_identifies_pollable_resource(api: dict[str, Any]) -> None:
    response = api["paths"]["/log/exports"]["post"]["responses"]["202"]
    response = dereference_local(response["$ref"], api)
    location = dereference_local(response["headers"]["Location"]["$ref"], api)
    assert location["required"]
    validator = Draft202012Validator(location["schema"])
    assert validator.is_valid("/api/v1/log/exports/exp-123")
    assert not validator.is_valid("/api/v1/log/exports")
    assert "/log/exports/{exportId}" in api["paths"]


def test_paging_and_event_stream(api: dict[str, Any]) -> None:
    for path in (
        "/cases",
        "/decisions",
        "/cases/{caseId}/actions",
        "/log/records",
        "/decision-types",
        "/agents",
        "/rule-sets",
    ):
        operation = api["paths"][path]["get"]
        refs = {parameter["$ref"] for parameter in operation["parameters"] if "$ref" in parameter}
        assert {"#/components/parameters/Cursor", "#/components/parameters/PageSize"} <= refs
    assert "next" in api["components"]["schemas"]["Page"]["properties"]
    event = api["paths"]["/events"]["get"]
    assert any(p.get("name") == "Last-Event-ID" for p in event["parameters"])
    stream = api["components"]["responses"]["EventStream"]["content"]["text/event-stream"]
    assert stream["x-event-schema"]["$ref"] == "#/components/schemas/DecisionEvent"


def test_etag_page_limit_and_problem_types(api: dict[str, Any]) -> None:
    headers = api["components"]["headers"]
    etag = Draft202012Validator(headers["ETag"]["schema"])
    assert etag.is_valid('"2:sha256:' + "a" * 64 + ':7"')
    assert not etag.is_valid('"2:sha256:' + "a" * 64 + '"')
    assert api["components"]["parameters"]["IfMatch"]["schema"] == headers["ETag"]["schema"]
    page_size = Draft202012Validator(api["components"]["parameters"]["PageSize"]["schema"])
    assert page_size.is_valid(100)
    assert not page_size.is_valid(101)
    assert not page_size.is_valid(0)
    problem = Draft202012Validator(api["components"]["schemas"]["Problem"])
    for problem_type in ProblemType:
        details = problem_details(problem_type)
        assert details["status"] == problem_type.status_code
        assert problem.is_valid(details)
        for wrong_status in (400, 403, 409, 410, 412, 422, 428, 500):
            if wrong_status != problem_type.status_code:
                assert not problem.is_valid({**details, "status": wrong_status})
