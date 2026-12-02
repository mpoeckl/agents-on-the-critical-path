"""Check JSON Schema contracts and examples from implementation plan section 15.7."""

import json
from pathlib import Path
from typing import Any

import pytest
from critical_path.decision_log.catalogue import EVENT_TYPE_WRITERS
from critical_path.decision_log.evidence import EvidenceKind
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).parents[2]
CONTRACTS = ROOT / "contracts"
SCHEMAS = sorted(CONTRACTS.rglob("*.schema.json"))
EXAMPLES = sorted(CONTRACTS.rglob("examples/*.json"))


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def schemas_and_registry() -> tuple[dict[Path, dict[str, Any]], Registry[Any]]:
    schemas = {path: load_json(path) for path in SCHEMAS}
    resources = [(schema["$id"], Resource.from_contents(schema)) for schema in schemas.values()]

    def reject_unregistered_reference(uri: str) -> Resource[Any]:
        raise ValueError(f"Unregistered schema identifier: {uri}")

    registry = Registry(retrieve=reject_unregistered_reference).with_resources(resources)
    return schemas, registry


def test_schemas_are_valid_with_unique_ids(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, _ = schemas_and_registry
    identifiers = [schema["$id"] for schema in schemas.values()]

    assert len(identifiers) == len(set(identifiers))
    for schema in schemas.values():
        Draft202012Validator.check_schema(schema)


def test_audit_event_catalogue_matches_contract_enum(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, _ = schemas_and_registry
    schema = schemas[CONTRACTS / "decision-log/audit-record.schema.json"]

    assert set(schema["properties"]["eventType"]["enum"]) == set(EVENT_TYPE_WRITERS)


def test_evidence_kind_catalogue_matches_contract_enum(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, _ = schemas_and_registry
    schema = schemas[CONTRACTS / "decision-log/evidence-reference.schema.json"]

    assert set(schema["properties"]["kind"]["enum"]) == {kind.value for kind in EvidenceKind}


def test_every_example_validates(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry

    for example_path in EXAMPLES:
        schema_name = example_path.name.split(".", 1)[0]
        schema_path = example_path.parent.parent / f"{schema_name}.schema.json"
        schema = schemas[schema_path]
        validator = Draft202012Validator(schema, registry=registry)
        assert validator.is_valid(load_json(example_path)), example_path


def test_envelope_refusals(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    schema = schemas[CONTRACTS / "exchange/envelope.schema.json"]
    validator = Draft202012Validator(schema, registry=registry)
    example = load_json(CONTRACTS / "exchange/examples/envelope.json")

    unknown_attribute = {**example, "unexpected": True}
    wrong_prefix = {**example, "id": "cor-00000000000000000000000000"}

    assert not validator.is_valid(unknown_attribute)
    assert not validator.is_valid(wrong_prefix)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("references", []),
        ("references", ["one", "one"]),
        ("references", [""]),
        ("references", [str(i) for i in range(11)]),
        ("sender", ""),
        ("sender", " \t\n"),
        ("reportedAt", "2026-13-15T10:00:00Z"),
        ("reportedAt", "2026-01-15T10:00:00+00:00"),
        ("note", "a" * 2001),
        ("unexpected", True),
    ],
)
def test_candidate_event_refusals(
    field: str,
    value: Any,
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    validator = Draft202012Validator(
        schemas[CONTRACTS / "exchange/candidate-event.schema.json"],
        registry=registry,
        format_checker=FormatChecker(),
    )
    example = load_json(CONTRACTS / "exchange/examples/candidate-event.json")
    assert not validator.is_valid({**example, field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("content", "must not be included"),
        ("eventType", "unknown.event"),
        ("actor", {"type": "person", "ref": "workflow-host"}),
        ("recordHash", "md5:" + "0" * 32),
    ],
)
def test_audit_record_refusals(
    field: str,
    value: Any,
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    schema = schemas[CONTRACTS / "decision-log/audit-record.schema.json"]
    validator = Draft202012Validator(schema, registry=registry)
    example = load_json(CONTRACTS / "decision-log/examples/audit-record.json")

    assert not validator.is_valid({**example, field: value})


@pytest.mark.parametrize(
    ("event_type", "subject_ref", "valid"),
    [
        ("actor-reference.erased", None, False),
        ("actor-reference.resolved", None, False),
        ("actor-reference.erased", "per-00000000000000000000000000", True),
        ("actor-reference.resolved", "per-00000000000000000000000000", True),
        ("actor-reference.erased", "lh-00000000000000000000000000", False),
        ("actor-reference.resolved", "lh-00000000000000000000000000", False),
        ("legal-hold.set", None, False),
        ("legal-hold.released", None, False),
        ("legal-hold.set", "lh-00000000000000000000000000", True),
        ("legal-hold.released", "lh-00000000000000000000000000", True),
        ("legal-hold.set", "per-00000000000000000000000000", False),
        ("legal-hold.released", "per-00000000000000000000000000", False),
        ("legal-hold.set", "lh-invalid", False),
        ("decision.approved", None, True),
        ("decision.approved", "per-00000000000000000000000000", False),
        ("decision.approved", "lh-00000000000000000000000000", False),
    ],
)
def test_subject_reference_event_requirements(
    event_type: str,
    subject_ref: str | None,
    valid: bool,
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    validator = Draft202012Validator(
        schemas[CONTRACTS / "decision-log/audit-record.schema.json"],
        registry=registry,
    )
    example = load_json(CONTRACTS / "decision-log/examples/audit-record.json")
    record = {**example, "eventType": event_type}
    if subject_ref is not None:
        record["subjectRef"] = subject_ref

    assert validator.is_valid(record) is valid


@pytest.mark.parametrize(
    ("decision_type", "valid"),
    [
        ("hello-decision", True),
        ("hello-decision@1", True),
        ("", False),
        ("@1", False),
        ("hello decision", False),
    ],
)
def test_legal_hold_decision_type_version_reference(
    decision_type: str,
    valid: bool,
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    validator = Draft202012Validator(
        schemas[CONTRACTS / "decision-log/audit-record.schema.json"],
        registry=registry,
    )
    example = load_json(CONTRACTS / "decision-log/examples/audit-record.legal-hold-set.json")
    example["versions"]["decisionType"] = decision_type

    assert validator.is_valid(example) is valid


def test_evidence_reference_refuses_non_sha256_hash(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    schema = schemas[CONTRACTS / "decision-log/evidence-reference.schema.json"]
    validator = Draft202012Validator(schema, registry=registry)
    example = load_json(CONTRACTS / "decision-log/examples/evidence-reference.json")

    assert not validator.is_valid({**example, "hash": "md5:" + "0" * 32})


def test_evidence_reference_accepts_decision_record(
    schemas_and_registry: tuple[dict[Path, dict[str, Any]], Registry[Any]],
) -> None:
    schemas, registry = schemas_and_registry
    validator = Draft202012Validator(
        schemas[CONTRACTS / "decision-log/evidence-reference.schema.json"], registry=registry
    )
    example = load_json(CONTRACTS / "decision-log/examples/evidence-reference.json")

    assert example["kind"] == EvidenceKind.DECISION_RECORD
    assert validator.is_valid(example)
    assert not validator.is_valid({**example, "kind": "unknown-kind"})
