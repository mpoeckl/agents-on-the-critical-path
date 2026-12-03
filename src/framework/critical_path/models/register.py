"""Pinned model register loading from sections 4.10, 8.4 and 14.7."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any

from critical_path.core.configuration import load_yaml
from critical_path.models.roles import ModelRole

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_IMAGE = re.compile(r".+@sha256:[0-9a-f]{64}\Z")
_REVISION = re.compile(r"[0-9a-f]{40}\Z")


@dataclass(frozen=True)
class ServingProfile:
    """A pinned model-serving runtime under sections 8.4 and 14.7."""

    name: str
    runtime: str
    image: str | None
    deployments: tuple[str, ...]


@dataclass(frozen=True)
class RegisteredModel:
    """A pinned model artefact and its release metadata under section 14.7."""

    model: str
    source: str
    packaged_from: str
    chat_template: str
    licence: str
    version: str
    pinned_by: str
    digest: str | None
    format: str
    quantisation: str
    parameters: str
    serving_profiles: tuple[str, ...]
    deployments: tuple[str, ...]
    roles: tuple[str, ...]
    evaluation_results: tuple[Any, ...]
    retirement_date: str | None
    replacement: str | None


@dataclass(frozen=True)
class ModelRegister:
    """Immutable model and serving-profile records from section 14.7."""

    serving_profiles: Mapping[str, ServingProfile]
    models: Mapping[str, RegisteredModel]


def load_model_register(
    path: str | Path, *, roles: Mapping[str, ModelRole] | None = None
) -> ModelRegister:
    """Load pinned model metadata and verify role references under sections 4.10 and 14.7."""
    raw = load_yaml(path)
    if not isinstance(raw, dict) or set(raw) != {"servingProfiles", "models"}:
        raise ValueError("Invalid model register")
    raw_profiles = raw["servingProfiles"]
    raw_models = raw["models"]
    if not isinstance(raw_profiles, dict) or not raw_profiles or not isinstance(raw_models, list):
        raise ValueError("Invalid model register")

    profiles: dict[str, ServingProfile] = {}
    for name, value in raw_profiles.items():
        if not isinstance(name, str) or not name or not isinstance(value, dict):
            raise ValueError("Invalid serving profile")
        if set(value) != {"runtime", "image", "deployments"}:
            raise ValueError("Invalid serving profile")
        runtime = _string(value["runtime"])
        image = value["image"]
        if runtime in {"azure-openai", "foundry-local"}:
            if image is not None:
                raise ValueError("Managed serving profiles cannot have an image")
        elif not isinstance(image, str) or not _IMAGE.fullmatch(image):
            raise ValueError("Serving profile image must be pinned by digest")
        deployments = _unique_strings(value["deployments"])
        profiles[name] = ServingProfile(name, runtime, image, deployments)

    models: dict[str, RegisteredModel] = {}
    model_fields = {
        "model",
        "source",
        "packagedFrom",
        "chatTemplate",
        "licence",
        "version",
        "pinnedBy",
        "digest",
        "format",
        "quantisation",
        "parameters",
        "servingProfiles",
        "deployments",
        "roles",
        "evaluationResults",
        "retirementDate",
        "replacement",
    }
    for value in raw_models:
        if not isinstance(value, dict) or set(value) != model_fields:
            raise ValueError("Invalid model register entry")
        model = _string(value["model"])
        digest = value["digest"]
        if model in models:
            raise ValueError("Duplicate model")
        pinned_by = value["pinnedBy"]
        version = _string(value["version"])
        if pinned_by == "digest":
            if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                raise ValueError("Invalid model digest pin")
        elif pinned_by == "revision":
            if (
                not isinstance(digest, str)
                or not _DIGEST.fullmatch(digest)
                or not _REVISION.fullmatch(version)
            ):
                raise ValueError("Invalid model revision pin")
        elif pinned_by == "version":
            if digest is not None or any(
                value[field] != "managed" for field in ("format", "quantisation", "parameters")
            ):
                raise ValueError("Invalid managed model version pin")
        else:
            raise ValueError("Invalid model pin")
        chat_template = value["chatTemplate"]
        if chat_template not in {"bundled", "none"}:
            raise ValueError("Invalid model chat template")
        serving_profiles = _unique_strings(value["servingProfiles"])
        if any(profile not in profiles for profile in serving_profiles):
            raise ValueError("Unknown serving profile")
        if pinned_by == "version" and (
            not serving_profiles
            or any(profiles[profile].runtime != "azure-openai" for profile in serving_profiles)
        ):
            raise ValueError("Managed model version requires Azure OpenAI")
        deployments = _unique_strings(value["deployments"])
        model_roles = _unique_strings(value["roles"])
        results = value["evaluationResults"]
        if not isinstance(results, list):
            raise ValueError("Invalid model evaluation results")
        retirement_date = value["retirementDate"]
        if retirement_date is not None:
            if not isinstance(retirement_date, str):
                raise ValueError("Invalid model retirement date")
            try:
                date.fromisoformat(retirement_date)
            except ValueError:
                raise ValueError("Invalid model retirement date") from None
        replacement = value["replacement"]
        if replacement is not None:
            replacement = _string(replacement)
        models[model] = RegisteredModel(
            model=model,
            source=_string(value["source"]),
            packaged_from=_string(value["packagedFrom"]),
            chat_template=chat_template,
            licence=_string(value["licence"]),
            version=version,
            pinned_by=pinned_by,
            digest=digest,
            format=_string(value["format"]),
            quantisation=_string(value["quantisation"]),
            parameters=_string(value["parameters"]),
            serving_profiles=serving_profiles,
            deployments=deployments,
            roles=model_roles,
            evaluation_results=tuple(_freeze(item) for item in results),
            retirement_date=retirement_date,
            replacement=replacement,
        )

    if not models:
        raise ValueError("Model register has no models")
    if roles is not None:
        for role_name, role in roles.items():
            registered = models.get(role.model)
            if registered is None or role_name not in registered.roles:
                raise ValueError("Model role is missing from the register")
    return ModelRegister(
        serving_profiles=MappingProxyType(profiles),
        models=MappingProxyType(models),
    )


def _string(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Invalid model register string")
    return value


def _unique_strings(value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or any(not isinstance(item, str) or not item for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("Invalid or duplicate model register values")
    return tuple(value)


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value
