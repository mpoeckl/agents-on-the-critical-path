import copy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.models import load_model_register, load_model_roles

_ROOT = Path(__file__).resolve().parents[3]
_CONFIG = _ROOT / "config" / "models"
_REGISTER = _CONFIG / "register.yaml"


def _raw_register() -> dict[str, Any]:
    return yaml.safe_load(_REGISTER.read_text(encoding="utf-8"))


def _load(tmp_path: Path, raw: dict[str, Any], roles: Any = None):
    path = tmp_path / "register.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return load_model_register(path, roles=roles)


def test_loads_repository_register_with_local_roles() -> None:
    roles = load_model_roles(_CONFIG, zone="local", environment="inner-loop")
    register = load_model_register(_REGISTER, roles=roles)
    assert {
        "qwen2.5:7b-instruct",
        "all-minilm:22m",
        "qwen2.5-1.5b-instruct",
        "qwen2.5-7b-instruct",
        "all-minilm-l6-v2",
        "gpt-5.4-mini",
    } == set(register.models)
    assert register.models["qwen2.5:7b-instruct"].packaged_from == "Qwen/Qwen2.5-7B-Instruct"
    assert register.models["qwen2.5:7b-instruct"].chat_template == "bundled"
    assert register.models["all-minilm:22m"].chat_template == "none"
    assert register.models["all-minilm:22m"].digest.startswith("sha256:")
    assert register.serving_profiles["ollama-inner-loop"].runtime == "ollama"
    assert register.models["qwen2.5-1.5b-instruct"].pinned_by == "revision"
    assert register.models["qwen2.5-1.5b-instruct"].version == (
        "989aa7980e4cf806f80c7fef2b1adb7bc71aa306"
    )
    assert register.models["qwen2.5-7b-instruct"].version == (
        "a09a35458c702b33eeacc393d103063234e8bc28"
    )
    azure_model = register.models["gpt-5.4-mini"]
    assert azure_model.pinned_by == "version"
    assert azure_model.digest is None
    assert azure_model.format == azure_model.quantisation == azure_model.parameters == "managed"
    assert register.serving_profiles["azure-openai-data-zone"].image is None

    cloud_roles = load_model_roles(_CONFIG, zone="cloud", environment="inner-loop")
    cloud_register = load_model_register(_REGISTER, roles=cloud_roles)
    assert set(cloud_register.models[cloud_roles["extraction"].model].roles) == {
        "extraction",
        "reasoning",
    }
    tier_a_local = load_model_roles(
        _CONFIG,
        zone="local",
        environment="tier-a",
        environ={
            "MODEL_ENDPOINT_REASONING": "https://reasoning.example/v1",
            "MODEL_ENDPOINT_EMBEDDING": "https://embedding.example/v1",
        },
    )
    load_model_register(_REGISTER, roles=tier_a_local)
    tier_a_cloud = load_model_roles(
        _CONFIG,
        zone="cloud",
        environment="tier-a",
        environ={"MODEL_ENDPOINT_EXTRACTION": "https://openai.example/openai/v1"},
    )
    load_model_register(_REGISTER, roles=tier_a_cloud)


def test_register_loads_azure_local_roles_and_profile_deployments() -> None:
    deployments = ("local-pre-production", "local-production")
    for environment, deployment in zip(("pre-production", "production"), deployments, strict=True):
        roles = load_model_roles(
            _CONFIG,
            zone="local",
            environment=environment,
            environ={
                "MODEL_ENDPOINT_REASONING": "https://reasoning.example/v1",
                "MODEL_ENDPOINT_EMBEDDING": "https://embedding.example/v1",
            },
        )
        register = load_model_register(_REGISTER, roles=roles)
        assert register.serving_profiles["foundry-local"].deployments == deployments
        assert deployment in register.models[roles["reasoning"].model].deployments
        assert deployment in register.models[roles["embedding"].model].deployments


def test_register_records_service_image() -> None:
    compose = yaml.safe_load(
        (_ROOT / "deploy" / "inner-loop" / "compose.yaml").read_text(encoding="utf-8")
    )
    register = load_model_register(_REGISTER)
    assert (
        compose["services"]["model"]["image"]
        == register.serving_profiles["ollama-inner-loop"].image
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.update(unexpected=True),
        lambda value: value.pop("models"),
        lambda value: value["models"][0].pop("licence"),
        lambda value: value["models"][0].pop("chatTemplate"),
        lambda value: value["models"][0].update(chatTemplate="external-file"),
        lambda value: value["models"][0].update(unexpected=True),
        lambda value: value["models"][0].update(digest="sha256:" + "A" * 64),
        lambda value: value["servingProfiles"]["ollama-inner-loop"].update(
            image="ollama/ollama:0.40.19"
        ),
        lambda value: value["models"].append(copy.deepcopy(value["models"][0])),
        lambda value: value["models"][0].update(
            servingProfiles=["ollama-inner-loop", "ollama-inner-loop"]
        ),
    ],
)
def test_refuses_invalid_register(tmp_path: Path, mutate: Any) -> None:
    raw = _raw_register()
    mutate(raw)
    with pytest.raises(ValueError):
        _load(tmp_path, raw)


def test_refuses_duplicate_serving_profile_mapping(tmp_path: Path) -> None:
    raw = _raw_register()
    raw["models"][0]["servingProfiles"].append("ollama-inner-loop")
    with pytest.raises(ValueError):
        _load(tmp_path, raw)


@pytest.mark.parametrize(
    ("profile_runtime", "image"),
    [("azure-openai", "registry.example/model@sha256:" + "a" * 64), ("vllm", None)],
)
def test_serving_profile_image_null_only_for_azure_openai(
    tmp_path: Path, profile_runtime: str, image: str | None
) -> None:
    raw = _raw_register()
    raw["servingProfiles"]["ollama-inner-loop"] = {
        "runtime": profile_runtime,
        "image": image,
        "deployments": ["local-inner-loop"],
    }
    with pytest.raises(ValueError):
        _load(tmp_path, raw)


def test_foundry_local_profile_accepts_managed_runtime(tmp_path: Path) -> None:
    raw = _raw_register()
    raw["servingProfiles"]["foundry-local"] = {
        "runtime": "foundry-local",
        "image": None,
        "deployments": ["local-pre-production", "local-production"],
    }
    register = _load(tmp_path, raw)
    assert register.serving_profiles["foundry-local"].image is None


def test_foundry_local_profile_refuses_image(tmp_path: Path) -> None:
    raw = _raw_register()
    raw["servingProfiles"]["foundry-local"] = {
        "runtime": "foundry-local",
        "image": "registry.example/model@sha256:" + "a" * 64,
        "deployments": ["local-pre-production", "local-production"],
    }
    with pytest.raises(ValueError, match="Managed serving profiles"):
        _load(tmp_path, raw)


@pytest.mark.parametrize(
    "serving_profiles",
    [["foundry-local"], ["azure-openai-data-zone", "foundry-local"]],
)
def test_managed_model_version_requires_azure_openai(
    tmp_path: Path, serving_profiles: list[str]
) -> None:
    raw = _raw_register()
    raw["servingProfiles"]["foundry-local"] = {
        "runtime": "foundry-local",
        "image": None,
        "deployments": ["local-pre-production", "local-production"],
    }
    raw["models"][-1]["servingProfiles"] = serving_profiles
    with pytest.raises(ValueError, match="Azure OpenAI"):
        _load(tmp_path, raw)


def test_refuses_role_without_a_registered_model() -> None:
    roles = load_model_roles(_CONFIG, zone="local", environment="inner-loop")
    roles["embedding"] = replace(roles["embedding"], model="missing:1")
    with pytest.raises(ValueError, match="role"):
        load_model_register(_REGISTER, roles=roles)


def test_refuses_role_missing_from_model_record(tmp_path: Path) -> None:
    roles = load_model_roles(_CONFIG, zone="local", environment="inner-loop")
    raw = _raw_register()
    raw["models"][0]["roles"] = []
    with pytest.raises(ValueError, match="role"):
        _load(tmp_path, raw, roles)
