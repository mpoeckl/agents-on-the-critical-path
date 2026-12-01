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
    "/cases": {"get": ["Reader"]},
    "/cases/{caseId}": {"get": ["Reader"]},
    "/cases/{caseId}/runs": {"post": ["Approver", "Use-case owner", "Escalation owner"]},
    "/cases/{caseId}/closures": {"post": ["Escalation owner"]},
    "/runs/{runId}": {"get": ["Reader"]},
    "/runs/{runId}/trace": {"get": ["Approver", "Auditor", "Operator"]},
    "/decisions": {"get": ["Reader"]},
    "/decisions/{decisionId}": {"get": ["Reader"]},
    "/decisions/{decisionId}/versions/{version}": {
        "get": ["Approver", "Escalation owner", "Auditor"]
    },
    "/decisions/{decisionId}/approvals": {"post": ["Approver"]},
    "/decisions/{decisionId}/consents": {"post": ["Approver"]},
    "/decisions/{decisionId}/rejections": {"post": ["Approver"]},
    "/decisions/{decisionId}/handoff": {"get": ["Committer", "Approver"]},
    "/decisions/{decisionId}/reconciliation": {
        "get": ["Committer", "Approver", "Escalation owner", "Auditor"]
    },
    "/decisions/{decisionId}/reconciliation/reasons": {"post": ["Committer"]},
    "/decisions/{decisionId}/reconciliation/dispositions": {
        "post": ["Approver", "Escalation owner"]
    },
    "/decisions/{decisionId}/reconciliation/confirmations": {"post": ["Committer"]},
    "/cases/{caseId}/actions": {"get": ["Reader"]},
    "/actions/{actionId}": {"get": ["Reader"]},
    "/evidence/{hash}": {"get": ["Approver", "Auditor"]},
    "/log/records": {"get": ["Auditor", "Approver", "Records manager"]},
    "/log/exports": {"post": ["Auditor"]},
    "/log/exports/{exportId}": {"get": ["Auditor"]},
    "/log/verifications/latest": {"get": ["Auditor", "Operator"]},
    "/log/actor-references/{actorRef}": {
        "get": ["Auditor", "Approver", "Committer"],
        "delete": ["Records manager"],
    },
    "/log/legal-holds": {"post": ["Records manager"]},
    "/log/legal-holds/{holdId}": {"delete": ["Records manager"]},
    "/decision-types": {"get": ["Reader"]},
    "/decision-types/{id}": {"get": ["Reader"]},
    "/decision-types/{id}/switches": {"put": ["Use-case owner", "Security operations"]},
    "/agents": {"get": ["Use-case owner", "Auditor"]},
    "/rule-sets": {"get": ["Use-case owner", "Auditor"]},
    "/healthz": {"get": ["Platform"]},
    "/readyz": {"get": ["Platform"]},
    "/events": {"get": ["Reader"]},
}
METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
PROBLEM_TYPES = {
    "validation": 400,
    "authentication-failed": 401,
    "forbidden": 403,
    "not-eligible": 403,
    "self-approval": 403,
    "evidence-not-visible": 403,
    "not-found": 404,
    "method-not-allowed": 405,
    "superseded": 409,
    "expired": 409,
    "hash-mismatch": 409,
    "request-in-progress": 409,
    "legal-hold": 409,
    "cursor-expired": 410,
    "state-conflict": 412,
    "idempotency-conflict": 422,
    "rules-failed": 422,
    "precondition-required": 428,
    "internal-error": 500,
    "not-ready": 503,
}
BASE = {"401", "403", "default"}
READ = BASE | {"200", "404"}
PAGED = BASE | {"200", "400", "410"}
POST = BASE | {"400", "409", "422"}
COMMAND = POST | {"200", "404", "412", "428"}
RESPONSES = {
    ("/cases", "get"): PAGED,
    ("/cases/{caseId}", "get"): READ,
    ("/cases/{caseId}/runs", "post"): POST | {"202", "404"},
    ("/cases/{caseId}/closures", "post"): POST | {"200", "404"},
    ("/runs/{runId}", "get"): READ,
    ("/runs/{runId}/trace", "get"): READ,
    ("/decisions", "get"): PAGED,
    ("/decisions/{decisionId}", "get"): READ,
    ("/decisions/{decisionId}/versions/{version}", "get"): READ,
    ("/decisions/{decisionId}/approvals", "post"): COMMAND,
    ("/decisions/{decisionId}/consents", "post"): COMMAND,
    ("/decisions/{decisionId}/rejections", "post"): COMMAND,
    ("/decisions/{decisionId}/handoff", "get"): READ,
    ("/decisions/{decisionId}/reconciliation", "get"): READ,
    ("/decisions/{decisionId}/reconciliation/reasons", "post"): COMMAND,
    ("/decisions/{decisionId}/reconciliation/dispositions", "post"): COMMAND,
    ("/decisions/{decisionId}/reconciliation/confirmations", "post"): COMMAND,
    ("/cases/{caseId}/actions", "get"): PAGED | {"404"},
    ("/actions/{actionId}", "get"): READ,
    ("/evidence/{hash}", "get"): READ,
    ("/log/records", "get"): PAGED,
    ("/log/exports", "post"): POST | {"202"},
    ("/log/exports/{exportId}", "get"): READ,
    ("/log/verifications/latest", "get"): BASE | {"200", "404"},
    ("/log/actor-references/{actorRef}", "get"): READ,
    ("/log/actor-references/{actorRef}", "delete"): BASE | {"204", "404", "409"},
    ("/log/legal-holds", "post"): POST | {"201"},
    ("/log/legal-holds/{holdId}", "delete"): BASE | {"204", "404"},
    ("/decision-types", "get"): PAGED,
    ("/decision-types/{id}", "get"): READ,
    ("/decision-types/{id}/switches", "put"): READ | {"400"},
    ("/agents", "get"): PAGED,
    ("/rule-sets", "get"): PAGED,
    ("/healthz", "get"): {"200"},
    ("/readyz", "get"): {"200", "503"},
    ("/events", "get"): BASE | {"200", "410"},
}
ROLE_CONDITIONS = {
    ("/runs/{runId}/trace", "get"): ("Operator", "no evidence"),
    ("/decisions/{decisionId}/approvals", "post"): ("Approver", "eligible"),
    ("/decisions/{decisionId}/consents", "post"): (
        "eligible",
        "consenting role",
        "configured",
        "need not be the accountable approver role",
    ),
    ("/decisions/{decisionId}/rejections", "post"): ("Approver", "eligible"),
    ("/decisions/{decisionId}/reconciliation/dispositions", "post"): (
        "Escalation owner",
        "not-verified",
    ),
    ("/cases/{caseId}/actions", "get"): ("parameters", "Approver", "Auditor"),
    ("/actions/{actionId}", "get"): ("parameters", "Approver", "Auditor"),
    ("/evidence/{hash}", "get"): ("own decisions", "every cited source"),
    ("/log/records", "get"): ("own decisions", "retention", "legal hold"),
    ("/log/actor-references/{actorRef}", "get"): (
        "Approver and committer only for the actors of their own decisions",
        "every call is recorded as actor-reference.resolved",
    ),
}


@pytest.fixture(scope="module")
def api() -> dict[str, Any]:
    return yaml.safe_load(API.read_text(encoding="utf-8"))


def test_implemented_foundation_routes_match_openapi_roles() -> None:
    from decision_service.app import create
    from decision_service.routes import _API_ROLE_REQUIREMENTS, api_router
    from fastapi.routing import APIRoute

    expected_names = {
        "listCases",
        "getCase",
        "getRun",
        "getRunTrace",
        "listDecisions",
        "getDecision",
        "getProposalVersion",
        "getHandoff",
        "getReconciliation",
        "getEvidence",
        "listAuditRecords",
        "startAuditExport",
        "getAuditExport",
        "getLatestVerification",
        "resolveActorReference",
        "eraseActorReference",
        "setLegalHold",
        "releaseLegalHold",
        "approveDecision",
        "consentDecision",
        "rejectDecision",
        "recordReconciliationReason",
        "recordReconciliationDisposition",
        "confirmReconciliation",
        "closeCase",
        "requestRun",
        "listDecisionTypes",
        "getDecisionType",
        "updateDecisionTypeSwitches",
        "listAgents",
        "listRuleSets",
        "streamEvents",
        "liveness",
        "readiness",
    }
    authenticated_names = expected_names - {"liveness", "readiness"}
    spec = yaml.safe_load(API.read_text())
    app_routes = create().routes
    routes = {
        route.name: route
        for route in [*api_router.routes, *app_routes]
        if isinstance(route, APIRoute) and route.name in expected_names
    }

    assert set(routes) == expected_names
    for operation_name, route in routes.items():
        path = route.path.removeprefix("/api/v1")
        method = next(iter(route.methods)).lower()
        operation = spec["paths"][path][method]
        assert operation["operationId"] == operation_name
        if operation_name in authenticated_names:
            assert tuple(_API_ROLE_REQUIREMENTS[operation_name]) == tuple(operation["x-roles"])
            assert any(
                getattr(dependency.call, "__decision_operation__", None) == operation_name
                for dependency in route.dependant.dependencies
            )
        else:
            assert operation["security"] == []
            assert route.dependant.dependencies == []


def test_run_request_is_empty_and_returns_case(api: dict[str, Any]) -> None:
    operation = api["paths"]["/cases/{caseId}/runs"]["post"]
    body = dereference_local(operation["requestBody"]["$ref"], api)
    schema = (
        dereference_local(body["content"]["application/json"]["schema"]["$ref"], api)
        if "$ref" in body["content"]["application/json"]["schema"]
        else body["content"]["application/json"]["schema"]
    )
    assert schema == {"type": "object", "maxProperties": 0, "additionalProperties": False}
    response = dereference_local(operation["responses"]["202"]["$ref"], api)
    response_schema = dereference_local(
        response["content"]["application/json"]["schema"]["$ref"], api
    )
    assert response_schema == api["components"]["schemas"]["Case"]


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
    scheme = api["components"]["securitySchemes"]["entra"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    assert scheme["bearerFormat"] == "JWT"
    assert "Microsoft Entra ID access token" in scheme["description"]
    assert "signed-in user" in scheme["description"]
    assert "flows" not in scheme
    for path, expected in ROUTES.items():
        path_item = api["paths"][path]
        assert METHODS.intersection(path_item) == set(expected)
        for method, roles in expected.items():
            operation = path_item[method]
            assert operation["x-roles"] == roles
            conditions = ROLE_CONDITIONS.get((path, method))
            if conditions:
                assert all(text in operation["x-role-conditions"] for text in conditions)
            else:
                assert "x-role-conditions" not in operation
            assert operation.get("security", api["security"]) == (
                [] if path in {"/healthz", "/readyz"} else api["security"]
            )
            effective_servers = operation.get("servers", path_item.get("servers", api["servers"]))
            assert effective_servers == (
                [{"url": "/"}] if path in {"/healthz", "/readyz"} else [{"url": "/api/v1"}]
            )


def test_headers_problem_responses_and_commands(api: dict[str, Any]) -> None:
    assert set(RESPONSES) == {
        (path, method) for path, methods in ROUTES.items() for method in methods
    }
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
            assert set(operation["responses"]) == RESPONSES[path, method]
            for status, response in operation["responses"].items():
                resolved = dereference_local(response["$ref"], api)
                assert "X-Correlation-Id" in resolved["headers"]
                if status == "401":
                    challenge = dereference_local(
                        resolved["headers"]["WWW-Authenticate"]["$ref"], api
                    )
                    assert challenge["required"] is True
                    validator = Draft202012Validator(challenge["schema"])
                    assert validator.is_valid("Bearer")
                    assert not validator.is_valid("Basic")
                if status == "default" or int(status) >= 400:
                    assert "application/problem+json" in resolved["content"]
    assert "ETag" in api["components"]["responses"]["Decision"]["headers"]


def test_error_response_types_are_specific(api: dict[str, Any]) -> None:
    """Check response-specific type and status constraints under sections 10.1 and 10.3."""
    for (path, method), expected_statuses in RESPONSES.items():
        for status in expected_statuses:
            if status != "default" and int(status) < 400:
                continue
            response = api["paths"][path][method]["responses"][status]
            component = dereference_local(response["$ref"], api)
            schema = copy.deepcopy(component["content"]["application/problem+json"]["schema"])
            schema["allOf"][0] = api["components"]["schemas"]["Problem"]
            validator = Draft202012Validator(schema)
            allowed = {
                name
                for name, code in PROBLEM_TYPES.items()
                if code == (500 if status == "default" else int(status))
            }
            if status == "409":
                if method == "delete":
                    allowed = {"legal-hold"}
                elif path.startswith("/decisions/"):
                    allowed = {"superseded", "expired", "hash-mismatch", "request-in-progress"}
                else:
                    allowed = {"request-in-progress"}
            if status == "422" and not path.endswith("/dispositions"):
                allowed = {"idempotency-conflict"}
            for name, code in PROBLEM_TYPES.items():
                value = {"type": f"urn:problem:{name}", "title": "Title", "status": code}
                assert validator.is_valid(value) == (name in allowed), (path, method, status, name)
            assert not validator.is_valid(
                {"type": "urn:problem:unknown", "title": "Title", "status": 500}
            )
            assert not validator.is_valid(
                {
                    "type": "urn:problem:internal-error",
                    "title": "Title",
                    "status": 500,
                    "detail": "content",
                }
            )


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


def test_actor_erasure_requires_outcome_code_rule(api: dict[str, Any]) -> None:
    operation = api["paths"]["/log/actor-references/{actorRef}"]["delete"]
    rule = next(parameter for parameter in operation["parameters"] if parameter["name"] == "rule")
    assert rule["in"] == "query"
    assert rule["required"] is True
    assert rule["schema"]["$ref"] == "../common.schema.json#/$defs/outcomeCode"


def test_log_response_contracts_validate_and_reject_extra_properties(
    api: dict[str, Any],
) -> None:
    responses = api["components"]["responses"]
    samples = {
        "Verification": {
            "passed": True,
            "recordCount": 1,
            "chainCount": 1,
            "failureCodes": [],
            "failedChains": [],
            "verifiedAt": "2026-11-30T09:41:07Z",
        },
        "ActorReference": {"actorRef": "per-00000000000000000000000000", "directoryObjectId": "id"},
        "LegalHold": {
            "holdId": "lh-00000000000000000000000000",
            "caseId": "case-00000000000000000000000000",
        },
        "AuditExport": {"status": "pending"},
        "AuditExportAccepted": {
            "exportId": "exp-00000000000000000000000000",
            "status": "pending",
        },
    }
    for name, sample in samples.items():
        schema = responses[name]["content"]["application/json"]["schema"]
        validator = Draft202012Validator(schema)
        assert validator.is_valid(sample), name
        assert not validator.is_valid({**sample, "unexpected": True}), name
    for name in ("AuditExport", "AuditExportAccepted"):
        schema = responses[name]["content"]["application/json"]["schema"]
        assert schema["properties"]["status"]["enum"] == ["pending", "completed", "failed"]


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
    schema = api["components"]["schemas"]["Problem"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"type", "title", "status"}
    assert set(schema["required"]) == {"type", "title", "status"}
    patterns = {
        entry["properties"]["type"]["pattern"].removeprefix("(^|[/#:])").removesuffix("$"): entry[
            "properties"
        ]["status"]["const"]
        for entry in schema["oneOf"]
    }
    assert len(schema["oneOf"]) == len(PROBLEM_TYPES) == 20
    assert patterns == PROBLEM_TYPES
    assert {member.value for member in ProblemType} == PROBLEM_TYPES.keys()
    for problem_type in ProblemType:
        details = problem_details(problem_type)
        assert details["status"] == PROBLEM_TYPES[problem_type.value] == problem_type.status_code
        assert problem.is_valid(details)
    for name, status in PROBLEM_TYPES.items():
        value = {"type": f"urn:problem:{name}", "title": "Title", "status": status}
        assert problem.is_valid(value)
        for wrong_status in set(PROBLEM_TYPES.values()) - {status}:
            assert not problem.is_valid({**value, "status": wrong_status})
        assert not problem.is_valid({**value, "detail": "content"})
        assert not problem.is_valid({**value, "instance": "urn:example:1"})
        assert not problem.is_valid({**value, "other": "content"})
        assert not problem.is_valid({"type": value["type"], "status": status})
    assert not problem.is_valid({"type": "urn:problem:unknown", "title": "Title", "status": 500})
