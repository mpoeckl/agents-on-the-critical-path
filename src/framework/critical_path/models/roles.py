"""Model role configuration and pricing from sections 4.10 and 15.4."""

import ipaddress
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from critical_path.core.configuration import load_yaml
from critical_path.models.profiles import load_profiles

_ROLE_NAMES = {"extraction", "reasoning", "drafting", "embedding"}
_DATA_CLASSES = {"DC1", "DC2", "DC3", "DC4"}
_ENDPOINT_SETTING = re.compile(r"\$\{MODEL_ENDPOINT_([A-Z]+)\}\Z")


@dataclass(frozen=True)
class ModelRole:
    """A zone-specific model role with bounded access and prices under section 4.10."""

    name: str
    zone: str
    environment: str
    endpoint: str
    model: str
    authentication: str
    profile: str
    data_classes: frozenset[str]
    timeout_seconds: int
    max_output_tokens: int
    input_price_per_million: float
    output_price_per_million: float
    dimensions: int | None
    temperature: float | None = None
    reported_model: str | None = None

    def __post_init__(self) -> None:
        if self.reported_model is None:
            object.__setattr__(self, "reported_model", self.model)


def load_model_roles(
    directory: str | Path,
    *,
    zone: str,
    environment: str,
    environ: Mapping[str, str] | None = None,
) -> dict[str, ModelRole]:
    """Load and validate zone model roles from sections 4.10 and 15.4."""
    root = Path(directory)
    raw = load_yaml(root / f"{zone}-{environment}.yaml")
    if (
        not isinstance(raw, dict)
        or set(raw) != {"zone", "environment", "roles"}
        or raw["zone"] != zone
        or raw["environment"] != environment
        or not isinstance(raw["roles"], dict)
    ):
        raise ValueError("Invalid model role configuration")
    profiles = load_profiles(root / "profiles")
    settings = os.environ if environ is None else environ
    roles: dict[str, ModelRole] = {}
    for name, value in raw["roles"].items():
        if name not in _ROLE_NAMES or not isinstance(value, dict):
            raise ValueError("Invalid model role")
        if set(value) - {
            "endpoint",
            "model",
            "authentication",
            "profile",
            "dataClasses",
            "limits",
            "prices",
            "dimensions",
            "reportedModel",
        }:
            raise ValueError("Unknown model role member")
        endpoint = value.get("endpoint")
        if not isinstance(endpoint, str):
            raise ValueError("Invalid model endpoint")
        for key, member in value.items():
            if key != "endpoint" and _contains_setting_reference(member):
                raise ValueError("Invalid model role setting")
        setting_match = _ENDPOINT_SETTING.fullmatch(endpoint)
        if setting_match is not None:
            expected_setting = f"MODEL_ENDPOINT_{name.upper()}"
            if setting_match.group(0) != "${" + expected_setting + "}":
                raise ValueError("Invalid model endpoint setting")
            endpoint = settings.get(expected_setting, "")
            if not isinstance(endpoint, str) or not endpoint:
                raise ValueError("Model endpoint setting is required")
        elif "${" in endpoint or "}" in endpoint:
            raise ValueError("Invalid model endpoint setting")
        model = value.get("model")
        reported_model = value.get("reportedModel", model)
        authentication = value.get("authentication")
        profile_name = value.get("profile")
        parts = urlsplit(endpoint)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Invalid model endpoint")
        if authentication not in {"none", "service-account-token", "managed-identity"}:
            raise ValueError("Invalid model authentication")
        if authentication == "none" and not (
            parts.scheme in {"http", "https"} and parts.hostname in {"127.0.0.1", "localhost"}
        ):
            raise ValueError("Unauthenticated model endpoint must be loopback")
        if authentication == "service-account-token" and parts.scheme != "https":
            raise ValueError("Service-token model endpoint must use HTTPS")
        if authentication == "managed-identity" and (
            parts.scheme != "https" or _is_loopback_host(parts.hostname)
        ):
            raise ValueError("Managed-identity model endpoint must use non-loopback HTTPS")
        if not isinstance(model, str) or not model:
            raise ValueError("Invalid model name")
        if not isinstance(reported_model, str) or not reported_model:
            raise ValueError("Invalid reported model name")
        if not isinstance(profile_name, str) or profile_name not in profiles:
            raise ValueError("Unknown model profile")
        profile = profiles[profile_name]
        if (name == "embedding") != (profile.operation == "embeddings"):
            raise ValueError("Model profile operation does not match role")
        data_classes = value.get("dataClasses")
        limits = value.get("limits")
        prices = value.get("prices")
        if (
            not isinstance(data_classes, list)
            or not data_classes
            or any(not isinstance(item, str) or item not in _DATA_CLASSES for item in data_classes)
            or not isinstance(limits, dict)
            or not {"timeoutSeconds", "maxOutputTokens"} <= set(limits)
            or set(limits) - {"timeoutSeconds", "maxOutputTokens", "temperature"}
            or not isinstance(prices, dict)
            or set(prices) != {"inputPerMillion", "outputPerMillion"}
        ):
            raise ValueError("Invalid model role bounds")
        timeout = limits["timeoutSeconds"]
        max_output = limits["maxOutputTokens"]
        input_price = prices["inputPerMillion"]
        output_price = prices["outputPerMillion"]
        dimensions = value.get("dimensions")
        temperature = limits.get("temperature")
        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or timeout <= 0
            or not isinstance(max_output, int)
            or isinstance(max_output, bool)
            or max_output <= 0
            or not isinstance(input_price, (int, float))
            or isinstance(input_price, bool)
            or not math.isfinite(input_price)
            or input_price < 0
            or not isinstance(output_price, (int, float))
            or isinstance(output_price, bool)
            or not math.isfinite(output_price)
            or output_price < 0
            or (
                name == "embedding"
                and (
                    not isinstance(dimensions, int)
                    or isinstance(dimensions, bool)
                    or dimensions <= 0
                )
            )
            or (name != "embedding" and "dimensions" in value)
            or (
                "temperature" in limits
                and (
                    name == "embedding"
                    or not isinstance(temperature, (int, float))
                    or isinstance(temperature, bool)
                    or not math.isfinite(temperature)
                    or not 0 <= temperature <= 2
                )
            )
        ):
            raise ValueError("Invalid model role bounds")
        roles[name] = ModelRole(
            name=name,
            zone=zone,
            environment=environment,
            endpoint=endpoint,
            model=model,
            authentication=authentication,
            profile=profile_name,
            data_classes=frozenset(data_classes),
            timeout_seconds=timeout,
            max_output_tokens=max_output,
            input_price_per_million=float(input_price),
            output_price_per_million=float(output_price),
            dimensions=dimensions,
            temperature=float(temperature) if temperature is not None else None,
            reported_model=reported_model,
        )
    return roles


def _contains_setting_reference(value: object) -> bool:
    if isinstance(value, str):
        return "${" in value or "}" in value
    if isinstance(value, dict):
        return any(
            _contains_setting_reference(key) or _contains_setting_reference(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_setting_reference(item) for item in value)
    return False


def _is_loopback_host(hostname: str | None) -> bool:
    if hostname is None:
        return False
    if hostname.lower() == "localhost" or hostname.lower().endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def cost(role: ModelRole, input_tokens: int, output_tokens: int) -> float:
    """Calculate configured list-price cost under section 4.10."""
    if (
        not isinstance(input_tokens, int)
        or isinstance(input_tokens, bool)
        or input_tokens < 0
        or not isinstance(output_tokens, int)
        or isinstance(output_tokens, bool)
        or output_tokens < 0
    ):
        raise ValueError("Token counts must be non-negative integers")
    return (
        input_tokens * role.input_price_per_million + output_tokens * role.output_price_per_million
    ) / 1_000_000
