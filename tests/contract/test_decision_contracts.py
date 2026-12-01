"""Verify decision contracts against sections 5.2 to 5.8 and 10.4 to 10.5."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.core.canonical import proposal_content_hash
from critical_path.decision_log.access import proposal_for_caller
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).parents[2]
CONTRACTS = ROOT / "contracts"
DECISION = CONTRACTS / "decision"
EXAMPLES = sorted((DECISION / "examples").glob("*.json"))


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def registry() -> Registry[Any]:
    resources = []
    for path in CONTRACTS.rglob("*.schema.json"):
        schema = load_json(path)
        Draft202012Validator.check_schema(schema)
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Registry().with_resources(resources)


def validator(name: str, registry: Registry[Any], definition: str | None = None) -> Any:
    schema = load_json(DECISION / f"{name}.schema.json")
    if definition:
        schema = {"$ref": f"{schema['$id']}#/$defs/{definition}"}
    return Draft202012Validator(schema, registry=registry)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.name)
def test_examples_and_unknown_properties(path: Path, registry: Registry[Any]) -> None:
    name = path.name.split(".", 1)[0]
    example = load_json(path)
    check = validator(name, registry)
    assert check.is_valid(example)
    assert not check.is_valid({**example, "unexpected": "content"})


def test_every_decision_schema_has_example() -> None:
    assert {path.name.removesuffix(".schema.json") for path in DECISION.glob("*.schema.json")} == {
        path.name.split(".", 1)[0] for path in EXAMPLES
    }


def test_config_matches_example_and_schema(registry: Registry[Any]) -> None:
    config = yaml.safe_load(
        (ROOT / "config/decision-types/hello-decision.yaml").read_text(encoding="utf-8")
    )
    example = load_json(DECISION / "examples/decision-type.json")
    assert config["approverMapping"]["clearance"] == "DC1"
    assert example["approverMapping"]["clearance"] == "DC2"
    example["approverMapping"]["clearance"] = "DC1"
    assert config == example
    assert validator("decision-type", registry).is_valid(config)
    assert {limit["kind"] for limit in config["r3"]["limits"]} == {
        "number",
        "quantity",
        "duration",
    }
    assert all(limit["scope"] == "case" for limit in config["r3"]["limits"])


def test_proposal_hash_matches_example() -> None:
    example = load_json(DECISION / "examples/proposal-version.json")
    assert example["contentHash"] == proposal_content_hash(example)
    for name in ("approval", "decision", "handoff"):
        assert (
            load_json(DECISION / f"examples/{name}.json")["contentHash"] == example["contentHash"]
        )


@pytest.mark.parametrize(
    ("name", "path", "value"),
    [
        ("proposal-version", ("options", 0, "values", 0, "extra"), True),
        ("proposal-version", ("options", 1, "ruleResults", 0, "result"), "unknown"),
        ("proposal-version", ("options", 0, "values", 0, "origin"), "tool"),
        ("proposal-version", ("label", "dataClass"), "DC5"),
        ("proposal-version", ("inputSnapshot", "baseVersions", 0, "extra"), True),
        ("decision", ("state",), "Superseded"),
        ("handoff", ("recipient", "extra"), True),
        ("committed-change", ("changedFields", 0, "extra"), True),
        ("reconciliation", ("outcome",), "reconciled"),
        ("action", ("state",), "Unknown"),
        ("decision-type", ("switches", "extra"), True),
        ("decision-type", ("r3", "limits", 0, "scope"), "global"),
        ("decision-event", ("data", "state"), "SensitiveContent"),
        ("decision-event", ("data", "content"), "secret"),
        ("decision-event", ("type",), "model.called"),
    ],
)
def test_refusals(
    name: str, path: tuple[str | int, ...], value: object, registry: Registry[Any]
) -> None:
    example = load_json(DECISION / f"examples/{name}.json")
    item = example
    for key in path[:-1]:
        item = item[key]
    item[path[-1]] = value
    assert not validator(name, registry).is_valid(example)


def test_pre_proposal_action_and_binding(registry: Registry[Any]) -> None:
    check = validator("action", registry)
    example = load_json(DECISION / "examples/action.pre-proposal.json")
    assert check.is_valid(example)
    assert not check.is_valid({**example, "version": 1})
    assert not check.is_valid({**example, "decisionId": "dec-00000000000000000000000001"})


def test_action_allows_parameters_to_be_withheld(registry: Registry[Any]) -> None:
    action = load_json(DECISION / "examples/action.json")
    del action["parameters"]
    assert validator("action", registry).is_valid(action)


def test_decision_event_requires_sequence(registry: Registry[Any]) -> None:
    event = load_json(DECISION / "examples/decision-event.json")
    del event["data"]["stateSequence"]
    assert not validator("decision-event", registry).is_valid(event)


@pytest.mark.parametrize(
    ("event_type", "field", "identifier"),
    [
        ("case.opened", "caseId", "case-00000000000000000000000001"),
        ("action.requested", "actionId", "act-00000000000000000000000001"),
        ("proposal.versioned", "decisionId", "dec-00000000000000000000000001"),
        ("decision.queued", "decisionId", "dec-00000000000000000000000001"),
        ("handoff.issued", "handoffId", "ho-00000000000000000000000001"),
        ("readback.observed", "handoffId", "ho-00000000000000000000000001"),
        ("reconciliation.recorded", "handoffId", "ho-00000000000000000000000001"),
        ("deviation.disposed", "handoffId", "ho-00000000000000000000000001"),
    ],
)
def test_event_requires_group_identifier(
    event_type: str, field: str, identifier: str, registry: Registry[Any]
) -> None:
    event = load_json(DECISION / "examples/decision-event.json")
    event["type"] = event_type
    event["data"] = {field: identifier}
    if field == "decisionId":
        event["data"]["stateSequence"] = 1
    check = validator("decision-event", registry)
    assert check.is_valid(event)
    del event["data"][field]
    event["data"]["caseId" if field != "caseId" else "actionId"] = (
        "case-00000000000000000000000001" if field != "caseId" else "act-00000000000000000000000001"
    )
    assert not check.is_valid(event)


@pytest.mark.parametrize("excluded", ["excludeCaseOpener", "excludeTriggerSupplier"])
def test_self_approval_exclusions_are_mandatory(excluded: str, registry: Registry[Any]) -> None:
    config = load_json(DECISION / "examples/decision-type.json")
    config["segregationOfDuties"][excluded] = False
    assert not validator("decision-type", registry).is_valid(config)


@pytest.mark.parametrize("kind", ["number", "quantity", "duration"])
def test_each_r3_limit_is_mandatory_when_allowed(kind: str, registry: Registry[Any]) -> None:
    config = load_json(DECISION / "examples/decision-type.json")
    config["r3"]["limits"] = [limit for limit in config["r3"]["limits"] if limit["kind"] != kind]
    check = validator("decision-type", registry)
    assert not check.is_valid(config)
    config["r3"]["allowed"] = False
    assert check.is_valid(config)


@pytest.mark.parametrize(
    ("name", "definition", "body", "valid"),
    [
        (
            "approval",
            "rejectionRequest",
            {
                "version": 1,
                "contentHash": "sha256:" + "0" * 64,
                "outcome": "rejected",
                "reason": "Not suitable.",
            },
            True,
        ),
        (
            "approval",
            "rejectionRequest",
            {
                "version": 1,
                "contentHash": "sha256:" + "0" * 64,
                "outcome": "approved",
                "reason": "No.",
            },
            False,
        ),
        (
            "reconciliation",
            "reasonRequest",
            {"handoffId": "ho-00000000000000000000000001", "reason": "Reason."},
            True,
        ),
        ("reconciliation", "reasonRequest", {"reason": "Reason."}, False),
        (
            "reconciliation",
            "dispositionRequest",
            {
                "handoffId": "ho-00000000000000000000000001",
                "outcome": "accepted",
                "reason": "Accept.",
            },
            True,
        ),
        (
            "reconciliation",
            "dispositionRequest",
            {"handoffId": "ho-00000000000000000000000001", "outcome": "accepted"},
            False,
        ),
        (
            "reconciliation",
            "dispositionRequest",
            {
                "handoffId": "ho-00000000000000000000000001",
                "outcome": "closed",
                "requestNewRun": True,
            },
            True,
        ),
        (
            "reconciliation",
            "dispositionRequest",
            {
                "handoffId": "ho-00000000000000000000000001",
                "outcome": "correction",
                "requestNewRun": True,
            },
            False,
        ),
        (
            "reconciliation",
            "confirmationRequest",
            {
                "handoffId": "ho-00000000000000000000000001",
                "outcome": "committed",
                "recordRef": "record-1",
            },
            True,
        ),
        (
            "reconciliation",
            "confirmationRequest",
            {"handoffId": "ho-00000000000000000000000001", "outcome": "committed"},
            False,
        ),
        (
            "reconciliation",
            "confirmationRequest",
            {
                "handoffId": "ho-00000000000000000000000001",
                "outcome": "nothing-committed",
                "recordRef": "record-1",
            },
            False,
        ),
    ],
)
def test_request_definitions(
    name: str, definition: str, body: dict[str, Any], valid: bool, registry: Registry[Any]
) -> None:
    check = validator(name, registry, definition)
    assert check.is_valid(body) is valid
    if valid:
        assert not check.is_valid({**body, "unexpected": True})


def test_handoff_invalidation_fields_are_paired(registry: Registry[Any]) -> None:
    handoff = load_json(DECISION / "examples/handoff.json")
    check = validator("handoff", registry)
    assert check.is_valid(handoff)
    handoff["change"][0] = {
        "object": "sample-record:R-17",
        "field": "plannedEffort",
        "value": 6,
        "source": "decision record",
    }
    assert check.is_valid(handoff)
    del handoff["change"][0]["object"]
    assert not check.is_valid(handoff)
    handoff["change"][0]["object"] = handoff["baseVersions"][0]["object"]
    handoff["change"][0]["withheld"] = True
    assert not check.is_valid(handoff)
    del handoff["change"][0]["withheld"]
    handoff["invalidatedAt"] = "2026-11-30T16:00:00Z"
    assert not check.is_valid(handoff)
    handoff["invalidationReason"] = "superseded"
    assert check.is_valid(handoff)


def test_withheld_proposal_elements_are_marked(registry: Registry[Any]) -> None:
    proposal = load_json(DECISION / "examples/proposal-version.json")
    proposal["citations"] = [{"withheld": True}]
    proposal["options"][0]["values"] = [{"withheld": True}]
    proposal["options"][0]["rationale"] = {"withheld": True}
    proposal["options"][1] = {"optionId": "OPT-2", "withheld": True}
    check = validator("proposal-version", registry)
    assert check.is_valid(proposal)
    proposal["options"][0]["rationale"]["text"] = "Not withheld"
    assert not check.is_valid(proposal)


def test_caller_proposal_representations_validate_against_the_contract(
    registry: Registry[Any],
) -> None:
    proposal = load_json(DECISION / "examples/proposal-version.json")
    check = validator("proposal-version", registry)
    low_clearance = AccessScope(frozenset(), DataClass.DC1, frozenset())
    hidden_label = proposal_for_caller(proposal, low_clearance, lambda _hash: None)
    assert check.is_valid(hidden_label)
    assert hidden_label["contentHash"] == proposal["contentHash"]

    visible_label = AccessScope(frozenset(), DataClass.DC2, frozenset())
    hidden_source = proposal_for_caller(proposal, visible_label, lambda _hash: None)
    assert check.is_valid(hidden_source)
    assert hidden_source["options"][0]["rationale"] == {"withheld": True}
    assert hidden_source["contentHash"] == proposal["contentHash"]


def test_rules_only_proposal_without_model_versions(registry: Registry[Any]) -> None:
    proposal = load_json(DECISION / "examples/proposal-version.json")
    for key in ("agent", "prompt", "model"):
        del proposal["versions"][key]
    assert validator("proposal-version", registry).is_valid(proposal)
    del proposal["versions"]["workflow"]
    assert not validator("proposal-version", registry).is_valid(proposal)


def test_consent_mapping_rules(registry: Registry[Any]) -> None:
    config = load_json(DECISION / "examples/decision-type.json")
    check = validator("decision-type", registry)
    consent = {"ruleReason": "requires-consent:review", "role": "HelloReviewer"}
    config["approverMapping"]["consents"] = [consent]
    assert check.is_valid(config)
    for invalid in (
        {"ruleReason": "Bad Reason", "role": "HelloReviewer"},
        {"ruleReason": "requires-consent"},
        {"role": "HelloReviewer"},
        {"ruleReason": "requires-consent", "role": ""},
        {"condition": "requires-consent", "roles": ["HelloReviewer"]},
        {**consent, "extra": True},
    ):
        config["approverMapping"]["consents"] = [invalid]
        assert not check.is_valid(config)
    del config["approverMapping"]["consents"]
    config["approverMapping"]["consentsPerOption"] = []
    assert not check.is_valid(config)


def test_approver_mapping_access_requirements(registry: Registry[Any]) -> None:
    config = load_json(DECISION / "examples/decision-type.json")
    check = validator("decision-type", registry)
    mapping = config["approverMapping"]
    schema = load_json(DECISION / "decision-type.schema.json")
    assert schema["properties"]["approverMapping"]["description"] == (
        "Clearance and access restrictions that the approver role requires. "
        "Eligibility requires them, so every eligible approver holds them; a run started by "
        "an event uses them with the case's organisational unit (section 4.13)."
    )
    for field in ("clearance", "restrictions"):
        value = mapping.pop(field)
        assert not check.is_valid(config)
        mapping[field] = value
    for clearance in ("DC1", "DC2", "DC3", "DC4"):
        mapping["clearance"] = clearance
        assert check.is_valid(config)
    for invalid in ("DC5", "", None, 2):
        mapping["clearance"] = invalid
        assert not check.is_valid(config)
    mapping["clearance"] = "DC2"
    for restrictions in ([], ["restricted"], ["restricted", "other"]):
        mapping["restrictions"] = restrictions
        assert check.is_valid(config)
    for invalid in ([""], ["restricted", "restricted"], [2], None, "restricted"):
        mapping["restrictions"] = invalid
        assert not check.is_valid(config)


def test_handoff_template_sources(registry: Registry[Any]) -> None:
    config = load_json(DECISION / "examples/decision-type.json")
    check = validator("decision-type", registry)
    item = config["handoffTemplate"][0]
    assert check.is_valid(config)
    del item["unit"]
    assert check.is_valid(config)
    for invalid in (
        {"field": "plannedEffort"},
        {"optionValue": "effortHours"},
        {"field": "plannedEffort", "source": "decision-record"},
        {"field": "plannedEffort", "optionValue": "effortHours", "unit": ""},
    ):
        config["handoffTemplate"] = [invalid]
        assert not check.is_valid(config)


def test_retention_rules_and_known_kinds(registry: Registry[Any]) -> None:
    config = load_json(DECISION / "examples/decision-type.json")
    check = validator("decision-type", registry)
    kinds = load_json(CONTRACTS / "decision-log/evidence-reference.schema.json")["properties"][
        "kind"
    ]["enum"]
    config["retention"]["kinds"] = dict.fromkeys(kinds, 30)
    assert check.is_valid(config)
    for invalid in (
        {"rule": "hello-records", "days": 0},
        {"rule": "hello-records", "days": 1.5},
        {"rule": "hello-records:detail", "days": 1},
        {"rule": "Hello", "days": 1},
        {"days": 1},
        {"rule": "hello-records"},
        {"rule": "hello-records", "days": 1, "kinds": {"unknown": 1}},
        {"rule": "hello-records", "days": 1, "kinds": {"readback": 0}},
        {"rule": "hello-records", "days": 1, "kinds": {"readback": 1.5}},
        {"rule": "hello-records", "days": 1, "extra": True},
    ):
        config["retention"] = invalid
        assert not check.is_valid(config)
    del config["retention"]
    config["retentionClass"] = "standard"
    assert not check.is_valid(config)


@pytest.mark.parametrize("name", ["committed-change", "reconciliation"])
def test_committed_change_requires_reference(name: str, registry: Registry[Any]) -> None:
    example = load_json(DECISION / f"examples/{name}.json")
    candidate = example if name == "committed-change" else example["candidates"][0]
    check = validator(name, registry)
    assert check.is_valid(example)
    candidate["commitRef"] = ""
    assert not check.is_valid(example)
    del candidate["commitRef"]
    assert not check.is_valid(example)


def test_committed_change_allows_withheld_changed_fields(registry: Registry[Any]) -> None:
    example = load_json(DECISION / "examples/committed-change.json")
    check = validator("committed-change", registry)
    assert check.is_valid(example)

    changed_field = example["changedFields"][0]
    changed_field["withheld"] = False
    assert not check.is_valid(example)
    changed_field["withheld"] = True
    changed_field["value"] = 6
    assert not check.is_valid(example)


def test_readback_reference_descriptions() -> None:
    committed = load_json(DECISION / "committed-change.schema.json")
    reconciliation = load_json(DECISION / "reconciliation.schema.json")
    assert "deduplicates candidates" in committed["properties"]["commitRef"]["description"]
    description = reconciliation["$defs"]["confirmationRequest"]["properties"]["recordRef"][
        "description"
    ]
    assert "object of the system of record" in description
    assert "reads it back by object" in description


@pytest.mark.parametrize(
    ("state", "outcome", "valid"),
    [
        ("Open", None, True),
        ("Open", "reconciled", False),
        ("Closed", None, False),
        ("Closed", "reconciled", True),
        ("Closed", "no-change", True),
        ("Closed", "not-verified", True),
        ("Closed", "handled-outside", True),
        ("Closed", "conflict", True),
        ("Closed", "deviation", True),
        ("Closed", "Invalid outcome", False),
        ("Escalated", None, True),
        ("Escalated", "no-supported-option", True),
        ("Escalated", "Invalid outcome", False),
    ],
)
def test_case_outcome_by_state(
    state: str, outcome: str | None, valid: bool, registry: Registry[Any]
) -> None:
    case = load_json(DECISION / "examples/case.json")
    case["state"] = state
    if outcome is not None:
        case["outcome"] = outcome
    assert validator("case", registry).is_valid(case) is valid


@pytest.mark.parametrize("filename", ["run.json", "run.rules-only.json"])
def test_run_requires_decision_type(filename: str, registry: Registry[Any]) -> None:
    run = load_json(DECISION / f"examples/{filename}")
    check = validator("run", registry)
    assert check.is_valid(run)
    run["decisionType"] = ""
    assert not check.is_valid(run)
    del run["decisionType"]
    assert not check.is_valid(run)


def test_open_run_does_not_require_input_snapshot_hash(registry: Registry[Any]) -> None:
    run = load_json(DECISION / "examples/run.rules-only.json")

    assert validator("run", registry).is_valid(run)
    assert "inputSnapshotHash" not in run
