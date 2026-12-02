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
    assert set(register.models) == {"qwen2.5:7b-instruct", "all-minilm:22m"}
    assert register.models["qwen2.5:7b-instruct"].packaged_from == "Qwen/Qwen2.5-7B-Instruct"
    assert register.models["qwen2.5:7b-instruct"].chat_template == "bundled"
    assert register.models["all-minilm:22m"].chat_template == "none"
    assert register.models["all-minilm:22m"].digest.startswith("sha256:")
    assert register.serving_profiles["ollama-inner-loop"].runtime == "ollama"

    cloud_roles = load_model_roles(_CONFIG, zone="cloud", environment="inner-loop")
    cloud_register = load_model_register(_REGISTER, roles=cloud_roles)
    assert set(cloud_register.models[cloud_roles["extraction"].model].roles) == {
        "extraction",
        "reasoning",
    }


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
    text = _REGISTER.read_text(encoding="utf-8")
    text = text.replace(
        "    deployments: [local-inner-loop, cloud-inner-loop]\nmodels:",
        "    deployments: [local-inner-loop, cloud-inner-loop]\n"
        "  ollama-inner-loop:\n"
        "    runtime: ollama\n"
        "    image: ollama/ollama:0.40.19@sha256:"
        "7e8c7ba387b11b09dcce1eff1118b1ab433564ed263434a7730c209f2ee346f4\n"
        "    deployments: [local-inner-loop, cloud-inner-loop]\nmodels:",
        1,
    )
    path = tmp_path / "register.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_model_register(path)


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
