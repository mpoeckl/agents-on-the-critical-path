from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.models import ModelRole, cost, load_model_roles

_ROOT = Path(__file__).resolve().parents[3]
_CONFIG = _ROOT / "config" / "models"


def test_loads_inner_loop_model_roles() -> None:
    roles = load_model_roles(_CONFIG, zone="local", environment="inner-loop")
    assert roles["reasoning"].model == "qwen2.5:7b-instruct"
    assert roles["embedding"].dimensions == 384
    assert roles["embedding"].data_classes == {"DC1", "DC2", "DC3", "DC4"}


def test_loads_tier_a_role_files() -> None:
    local = load_model_roles(
        _CONFIG,
        zone="local",
        environment="tier-a",
        environ={
            "MODEL_ENDPOINT_REASONING": "https://reasoning.example/v1",
            "MODEL_ENDPOINT_EMBEDDING": "https://embedding.example/v1",
        },
    )
    cloud = load_model_roles(
        _CONFIG,
        zone="cloud",
        environment="tier-a",
        environ={"MODEL_ENDPOINT_EXTRACTION": "https://openai.example/openai/v1"},
    )
    assert local["reasoning"].model == "qwen2.5-1.5b-instruct"
    assert local["embedding"].model == "all-minilm-l6-v2"
    assert cloud["extraction"].model == "gpt-5.4-mini"
    assert cloud["extraction"].reported_model == "gpt-5.4-mini-2026-03-17"


@pytest.mark.parametrize("environment", ["pre-production", "production"])
def test_loads_azure_local_role_files_with_endpoint_settings(environment: str) -> None:
    roles = load_model_roles(
        _CONFIG,
        zone="local",
        environment=environment,
        environ={
            "MODEL_ENDPOINT_REASONING": "https://reasoning.example/v1",
            "MODEL_ENDPOINT_EMBEDDING": "https://embedding.example/v1",
        },
    )
    assert roles["reasoning"].endpoint == "https://reasoning.example/v1"
    assert roles["reasoning"].model == "qwen2.5-7b-instruct"
    assert roles["reasoning"].authentication == "service-account-token"
    assert roles["embedding"].endpoint == "https://embedding.example/v1"
    assert roles["embedding"].model == "all-minilm-l6-v2"
    assert roles["embedding"].dimensions == 384


@pytest.mark.parametrize("environment", ["pre-production", "production"])
def test_azure_local_role_files_require_endpoint_settings(environment: str) -> None:
    with pytest.raises(ValueError, match="endpoint setting is required"):
        load_model_roles(_CONFIG, zone="local", environment=environment, environ={})


def _configuration(tmp_path: Path) -> dict[str, Any]:
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "chat.yaml").write_text(
        "profile: chat\noperation: chat-tools-structured\n", encoding="utf-8"
    )
    (tmp_path / "profiles" / "embedding.yaml").write_text(
        "profile: embedding\noperation: embeddings\n", encoding="utf-8"
    )
    return {
        "zone": "local",
        "environment": "inner-loop",
        "roles": {
            "reasoning": {
                "endpoint": "http://127.0.0.1:1234/v1",
                "model": "model",
                "authentication": "none",
                "profile": "chat",
                "dataClasses": ["DC1"],
                "limits": {"timeoutSeconds": 10, "maxOutputTokens": 10},
                "prices": {"inputPerMillion": 2, "outputPerMillion": 4},
            }
        },
    }


def _load(
    tmp_path: Path, config: dict[str, Any], environ: dict[str, str] | None = None
) -> dict[str, ModelRole]:
    (tmp_path / "local-inner-loop.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return load_model_roles(tmp_path, zone="local", environment="inner-loop", environ=environ)


def test_temperature_defaults_to_unset(tmp_path: Path) -> None:
    config = _configuration(tmp_path)
    assert _load(tmp_path, config)["reasoning"].temperature is None


def test_endpoint_setting_and_reported_model_are_loaded_from_environment(tmp_path: Path) -> None:
    config = _configuration(tmp_path)
    config["roles"]["reasoning"].update(
        endpoint="${MODEL_ENDPOINT_REASONING}",
        authentication="managed-identity",
        reportedModel="provider-model-version",
    )
    role = _load(tmp_path, config, {"MODEL_ENDPOINT_REASONING": "https://models.example/v1"})[
        "reasoning"
    ]
    assert role.endpoint == "https://models.example/v1"
    assert role.reported_model == "provider-model-version"


def test_reported_model_defaults_to_model(tmp_path: Path) -> None:
    config = _configuration(tmp_path)
    assert _load(tmp_path, config)["reasoning"].reported_model == "model"


@pytest.mark.parametrize(
    ("endpoint", "environ"),
    [
        ("${MODEL_ENDPOINT_REASONING}", {}),
        ("${MODEL_ENDPOINT_EMBEDDING}", {"MODEL_ENDPOINT_EMBEDDING": "https://models.example"}),
        ("${MODEL_ENDPOINT_REASONING}/v1", {"MODEL_ENDPOINT_REASONING": "https://models.example"}),
        (
            "https://${MODEL_ENDPOINT_REASONING}",
            {"MODEL_ENDPOINT_REASONING": "https://models.example"},
        ),
    ],
)
def test_refuses_missing_or_invalid_endpoint_setting(
    tmp_path: Path, endpoint: str, environ: dict[str, str]
) -> None:
    config = _configuration(tmp_path)
    config["roles"]["reasoning"].update(endpoint=endpoint, authentication="managed-identity")
    with pytest.raises(ValueError):
        _load(tmp_path, config, environ)


@pytest.mark.parametrize("endpoint", ["http://models.example", "https://localhost"])
def test_managed_identity_requires_non_loopback_https(tmp_path: Path, endpoint: str) -> None:
    config = _configuration(tmp_path)
    config["roles"]["reasoning"].update(endpoint=endpoint, authentication="managed-identity")
    with pytest.raises(ValueError):
        _load(tmp_path, config)


@pytest.mark.parametrize("temperature", [0, 0.7, 2])
def test_loads_chat_temperature(tmp_path: Path, temperature: float) -> None:
    config = _configuration(tmp_path)
    config["roles"]["reasoning"]["limits"]["temperature"] = temperature
    assert _load(tmp_path, config)["reasoning"].temperature == temperature


@pytest.mark.parametrize("temperature", [-0.1, 2.1, True, "0.7", None, float("nan"), float("inf")])
def test_refuses_invalid_temperature(tmp_path: Path, temperature: Any) -> None:
    config = _configuration(tmp_path)
    config["roles"]["reasoning"]["limits"]["temperature"] = temperature
    with pytest.raises(ValueError, match="^Invalid model role bounds$"):
        _load(tmp_path, config)


@pytest.mark.parametrize("temperature", [0, 0.7, 2, None])
def test_refuses_embedding_temperature(tmp_path: Path, temperature: float | None) -> None:
    config = _configuration(tmp_path)
    config["roles"]["embedding"] = {
        **config["roles"].pop("reasoning"),
        "profile": "embedding",
        "dimensions": 3,
    }
    config["roles"]["embedding"]["limits"]["temperature"] = temperature
    with pytest.raises(ValueError, match="^Invalid model role bounds$"):
        _load(tmp_path, config)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.update(unexpected=True),
        lambda value: value["roles"].update(unexpected={}),
        lambda value: value["roles"]["reasoning"].update(unexpected=True),
        lambda value: value["roles"]["reasoning"].update(profile="missing"),
        lambda value: value["roles"]["reasoning"].update(profile="embedding"),
        lambda value: value["roles"]["reasoning"].update(endpoint="https://model.example"),
        lambda value: value["roles"]["reasoning"].update(endpoint="http://user@127.0.0.1:1234"),
        lambda value: value["roles"]["reasoning"].update(
            endpoint="http://127.0.0.1:1234?key=value"
        ),
        lambda value: value["roles"]["reasoning"].update(endpoint="http://127.0.0.1:1234#fragment"),
        lambda value: value["roles"]["reasoning"].update(authentication="service-account-token"),
        lambda value: value["roles"]["reasoning"].update(dataClasses=["DC5"]),
        lambda value: value["roles"]["reasoning"]["limits"].update(timeoutSeconds=0),
        lambda value: value["roles"]["reasoning"]["limits"].update(maxOutputTokens=0),
        lambda value: value["roles"]["reasoning"]["prices"].update(inputPerMillion=-1),
        lambda value: value["roles"]["reasoning"].update(dimensions=12),
    ],
)
def test_refuses_invalid_model_role_configuration(tmp_path: Path, mutate: Any) -> None:
    config = _configuration(tmp_path)
    mutate(config)
    with pytest.raises(ValueError):
        _load(tmp_path, config)


def test_requires_dimensions_for_embedding_role(tmp_path: Path) -> None:
    config = _configuration(tmp_path)
    config["roles"]["embedding"] = {
        **config["roles"]["reasoning"],
        "profile": "embedding",
    }
    with pytest.raises(ValueError):
        _load(tmp_path, config)


def test_cost_uses_configured_per_million_prices() -> None:
    role = load_model_roles(_CONFIG, zone="local", environment="inner-loop")["reasoning"]
    role = replace(role, input_price_per_million=2, output_price_per_million=4)
    assert cost(role, 500_000, 250_000) == 2
    with pytest.raises(ValueError):
        cost(role, -1, 0)
