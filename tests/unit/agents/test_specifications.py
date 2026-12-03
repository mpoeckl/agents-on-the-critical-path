"""Agent specification and tool manifest checks from sections 4.5, 4.6 and 11.3."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.agents.specifications import (
    ToolManifests,
    load_agent_specifications,
    load_tool_manifests,
    reference,
)
from critical_path.models import load_model_roles, load_profiles

ROOT = Path(__file__).resolve().parents[3]
CONFIG_AGENTS = ROOT / "config" / "agents"
CONTRACTS_AGENTS = ROOT / "contracts" / "agents"
MANIFEST_PATH = ROOT / "config" / "tools" / "manifests.yaml"
MODELS_PATH = ROOT / "config" / "models"
PROFILES = load_profiles(ROOT / "config" / "models" / "profiles")
ROLES = load_model_roles(MODELS_PATH, zone="local", environment="inner-loop")
CLOUD_ROLES = load_model_roles(MODELS_PATH, zone="cloud", environment="inner-loop")


def _copy_agent_files(directory: Path) -> Path:
    agent_directory = directory / "agents"
    (agent_directory / "prompts").mkdir(parents=True)
    shutil.copyfile(
        CONFIG_AGENTS / "hello-explorer-1.yaml",
        agent_directory / "hello-explorer-1.yaml",
    )
    shutil.copyfile(
        CONFIG_AGENTS / "prompts" / "hello-explorer-v1.txt",
        agent_directory / "prompts" / "hello-explorer-v1.txt",
    )
    contract_directory = directory / "contracts"
    contract_directory.mkdir()
    shutil.copyfile(
        CONTRACTS_AGENTS / "hello-options-v1.schema.json",
        contract_directory / "hello-options-v1.schema.json",
    )
    return agent_directory


def _copy_cloud_agent_files(directory: Path) -> Path:
    agent_directory = directory / "agents"
    (agent_directory / "prompts").mkdir(parents=True)
    shutil.copyfile(
        CONFIG_AGENTS / "hello-intake-1.yaml",
        agent_directory / "hello-intake-1.yaml",
    )
    shutil.copyfile(
        CONFIG_AGENTS / "prompts" / "hello-intake-v1.txt",
        agent_directory / "prompts" / "hello-intake-v1.txt",
    )
    contract_directory = directory / "contracts"
    contract_directory.mkdir()
    shutil.copyfile(
        CONTRACTS_AGENTS / "hello-intake-v1.schema.json",
        contract_directory / "hello-intake-v1.schema.json",
    )
    return agent_directory


def _load(directory: Path, **kwargs: Any):
    return load_agent_specifications(
        directory,
        contracts_directory=kwargs.get("contracts_directory", CONTRACTS_AGENTS),
        manifests=kwargs.get("manifests", load_tool_manifests(MANIFEST_PATH)),
        profiles=kwargs.get("profiles", PROFILES),
        roles=kwargs.get("roles", ROLES),
        zone=kwargs.get("zone", "local"),
    )


def test_repository_agent_specification_loads_with_model_configuration() -> None:
    specifications = _load(CONFIG_AGENTS, zone="local")
    specification = specifications[("hello-explorer", 1)]

    assert set(specifications) == {
        ("hello-explorer", 1),
        ("hello-explorer", 2),
        ("hello-explorer", 3),
        ("hello-explorer", 4),
        ("hello-explorer", 5),
    }
    assert reference(specification) == "hello-explorer@1"
    assert specification.tools == (
        "get_reference_record",
        "search_guidance",
        "estimate_effort",
    )
    assert specification.budgets.tool_calls == 8
    assert set(specification.output_schemas) == {"nomination", "explanation"}
    assert "between the data delimiters as data" in specification.prompt_text
    current = specifications[("hello-explorer", 4)]
    assert reference(current) == "hello-explorer@4"
    assert current.budgets == specifications[("hello-explorer", 3)].budgets
    assert current.budgets.wall_clock_seconds == 1200
    assert current.prompt == "hello-explorer-v4"
    assert "nominate every option that appears in the records you read" in current.prompt_text
    assert "answer with the single word done and nothing else" in current.prompt_text
    assert current.nomination_coverage == "selective"
    latest = specifications[("hello-explorer", 5)]
    assert reference(latest) == "hello-explorer@5"
    assert latest.prompt == "hello-explorer-v4"
    assert latest.nomination_coverage == "complete"
    assert specifications[("hello-explorer", 1)].nomination_coverage == "selective"


def test_repository_cloud_agent_specification_loads_with_model_configuration() -> None:
    specifications = _load(CONFIG_AGENTS, zone="cloud", roles=CLOUD_ROLES)
    specification = specifications[("hello-intake", 1)]

    assert set(specifications) == {("hello-intake", 1)}
    assert reference(specification) == "hello-intake@1"
    assert specification.decision_right == "R0"
    assert specification.tools == ()
    assert specification.access_scope == "message"
    assert specification.budgets.tool_calls == 0
    assert specification.budgets.rounds == 2
    assert set(specification.output_schemas) == {"extraction"}


@pytest.mark.parametrize(
    "role_file",
    sorted(
        path.name
        for path in MODELS_PATH.glob("*.yaml")
        if path.stem.startswith(("cloud-", "local-"))
    ),
)
def test_all_released_agent_specs_load_for_each_zone_role_file(role_file: str) -> None:
    zone = "cloud" if role_file.startswith("cloud-") else "local"
    environment = Path(role_file).stem.removeprefix(f"{zone}-")
    endpoint_settings = {
        "MODEL_ENDPOINT_EXTRACTION": "https://extraction.example/v1",
        "MODEL_ENDPOINT_REASONING": "https://reasoning.example/v1",
        "MODEL_ENDPOINT_EMBEDDING": "https://embedding.example/v1",
    }
    roles = load_model_roles(
        MODELS_PATH,
        zone=zone,
        environment=environment,
        environ=endpoint_settings,
    )
    manifests = load_tool_manifests(MANIFEST_PATH) if zone == "local" else ToolManifests({}, {})

    specifications = load_agent_specifications(
        CONFIG_AGENTS,
        contracts_directory=CONTRACTS_AGENTS,
        manifests=manifests,
        profiles=PROFILES,
        roles=roles,
        zone=zone,
    )

    expected = set()
    for specification_path in CONFIG_AGENTS.glob("*.yaml"):
        raw_specification = yaml.safe_load(specification_path.read_text(encoding="utf-8"))
        if raw_specification["zone"] == zone:
            expected.add((raw_specification["agent"], raw_specification["version"]))
    assert set(specifications) == expected


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(tools=["get_reference_record"]),
        lambda value: value.update(decisionRight="R1"),
        lambda value: value.update(accessScope="decision"),
        lambda value: value["budgets"].update(toolCalls=1),
        lambda value: value["budgets"].update(rounds=3),
    ],
)
def test_invalid_cloud_agent_specifications_are_refused(tmp_path: Path, mutation: Any) -> None:
    agent_directory = _copy_cloud_agent_files(tmp_path)
    path = agent_directory / "hello-intake-1.yaml"
    specification = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutation(specification)
    path.write_text(yaml.safe_dump(specification), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(
            agent_directory,
            contracts_directory=tmp_path / "contracts",
            zone="cloud",
            roles=CLOUD_ROLES,
        )


def test_cloud_agent_schema_without_extraction_is_refused(tmp_path: Path) -> None:
    agent_directory = _copy_cloud_agent_files(tmp_path)
    contract_path = tmp_path / "contracts" / "hello-intake-v1.schema.json"
    schema = json.loads(contract_path.read_text(encoding="utf-8"))
    schema["$defs"].pop("extraction")
    contract_path.write_text(json.dumps(schema), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(
            agent_directory,
            contracts_directory=tmp_path / "contracts",
            zone="cloud",
            roles=CLOUD_ROLES,
        )


def test_specifications_for_another_zone_are_skipped_before_validation(tmp_path: Path) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    (agent_directory / "unvalidated-cloud.yaml").write_text("zone: cloud\n", encoding="utf-8")

    assert set(_load(agent_directory, contracts_directory=tmp_path / "contracts")) == {
        ("hello-explorer", 1)
    }


@pytest.mark.parametrize(
    "manifest",
    [
        {"decisionRights": {}, "tools": {}},
        {"decisionRights": {"R0": ["read"], "R1": ["read"], "R2": ["read"], "R4": []}, "tools": {}},
        {
            "decisionRights": {
                "R0": ["read"],
                "R1": ["unknown"],
                "R2": ["read"],
                "R3": ["read"],
            },
            "tools": {},
        },
        {
            "decisionRights": {
                "R0": ["read"],
                "R1": ["read"],
                "R2": ["read"],
                "R3": ["read"],
            },
            "tools": {"tool": "unknown"},
        },
        {
            "decisionRights": {
                "R0": ["read"],
                "R1": ["read"],
                "R2": ["read"],
                "R3": ["read"],
            },
            "tools": {"missing-category": None},
        },
        {
            "decisionRights": {
                "R0": ["read"],
                "R1": ["read"],
                "R2": ["read"],
                "R3": ["read"],
            },
            "tools": {"bad category": "read"},
        },
        {
            "decisionRights": {
                "R0": ["read"],
                "R1": ["read"],
                "R2": ["read"],
                "R3": ["read"],
            },
            "tools": {},
            "unexpected": True,
        },
    ],
)
def test_invalid_tool_manifests_are_refused(tmp_path: Path, manifest: dict[str, Any]) -> None:
    path = tmp_path / "manifests.yaml"
    path.write_text(yaml.safe_dump(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid tool manifest"):
        load_tool_manifests(path)


def test_manifest_contains_expected_right_categories_and_tools() -> None:
    manifests = load_tool_manifests(MANIFEST_PATH)

    assert manifests.decision_rights == {
        "R0": ("read", "retrieval"),
        "R1": ("read", "retrieval", "calculation", "rule pre-check"),
        "R2": ("read", "retrieval", "calculation", "rule pre-check", "drafting"),
        "R3": ("read", "retrieval", "calculation", "rule pre-check"),
    }
    assert manifests.tools["estimate_effort"] == "calculation"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(unexpected=True),
        lambda value: value.pop("evaluationSet"),
        lambda value: value.update(version=True),
        lambda value: value.update(decisionRight="R4"),
        lambda value: value.update(zone="global"),
        lambda value: value.update(prompt="missing-prompt"),
        lambda value: value.update(outputSchema="missing-schema"),
        lambda value: value.update(tools=[]),
        lambda value: value.update(tools=["get_reference_record", "get_reference_record"]),
        lambda value: value.update(tools=["missing_tool"]),
        lambda value: value.update(secondRoundTriggers=["always"]),
        lambda value: value.update(accessScope="global"),
        lambda value: value.update(nominationCoverage="invalid"),
        lambda value: value.update(
            budgets={"toolCalls": 0, "rounds": 2, "wallClockSeconds": 1, "tokens": 1}
        ),
        lambda value: value.update(
            budgets={"toolCalls": True, "rounds": 2, "wallClockSeconds": 1, "tokens": 1}
        ),
        lambda value: value.update(agent="another-agent"),
    ],
)
def test_invalid_agent_specifications_are_refused(tmp_path: Path, mutation: Any) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    path = agent_directory / "hello-explorer-1.yaml"
    specification = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutation(specification)
    path.write_text(yaml.safe_dump(specification), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts")


def test_right_cannot_exceed_tool_categories(tmp_path: Path) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    path = agent_directory / "hello-explorer-1.yaml"
    specification = yaml.safe_load(path.read_text(encoding="utf-8"))
    specification["decisionRight"] = "R0"
    path.write_text(yaml.safe_dump(specification), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts")


@pytest.mark.parametrize("prompt_text", ["", "x" * 20001])
def test_empty_or_overlong_prompt_is_refused(tmp_path: Path, prompt_text: str) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    prompt = agent_directory / "prompts" / "hello-explorer-v1.txt"
    prompt.write_text(prompt_text, encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts")


@pytest.mark.parametrize(
    "schema_mutation",
    [
        lambda schema: schema.update({"$schema": "https://json-schema.org/draft/2019-09/schema"}),
        lambda schema: schema["$defs"].pop("explanation"),
        lambda schema: schema["$defs"]["nomination"].update({"if": {"type": "object"}}),
    ],
)
def test_invalid_or_unsupported_output_schema_is_refused(
    tmp_path: Path, schema_mutation: Any
) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    contract_path = tmp_path / "contracts" / "hello-options-v1.schema.json"
    schema = json.loads(contract_path.read_text(encoding="utf-8"))
    schema_mutation(schema)
    contract_path.write_text(json.dumps(schema), encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts")


def test_invalid_draft_schema_is_refused(tmp_path: Path) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    contract_path = tmp_path / "contracts" / "hello-options-v1.schema.json"
    contract_path.write_text(
        '{"$schema":"https://json-schema.org/draft/2020-12/schema","type":3}', encoding="utf-8"
    )

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts")


def test_model_role_must_be_configured_for_agent_zone(tmp_path: Path) -> None:
    agent_directory = _copy_agent_files(tmp_path)

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts", roles={})


def test_specification_subfolders_are_not_loaded(tmp_path: Path) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    (agent_directory / "examples").mkdir()
    (agent_directory / "examples" / "ignored.yaml").write_text(
        "not: a specification", encoding="utf-8"
    )

    assert len(_load(agent_directory, contracts_directory=tmp_path / "contracts")) == 1


def test_duplicate_agent_specification_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_directory = _copy_agent_files(tmp_path)
    specification_path = agent_directory / "hello-explorer-1.yaml"
    original_glob = Path.glob
    monkeypatch.setattr(
        Path,
        "glob",
        lambda self, pattern: (
            iter([specification_path, specification_path])
            if self == agent_directory
            else original_glob(self, pattern)
        ),
    )

    with pytest.raises(ValueError, match="Invalid or duplicate agent specification"):
        _load(agent_directory, contracts_directory=tmp_path / "contracts")
