from __future__ import annotations

import subprocess  # noqa: S404
from pathlib import Path
from typing import Any, cast

import yaml  # type: ignore[import-untyped]

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
CAPABILITIES_PATH = ROOT / "infra/capabilities.yaml"
PLATFORM = ROOT / "deploy/platform"
VALID_STATUSES = {"ga", "preview", "not-available"}


def _load_capabilities() -> dict[str, Any]:
    result = cast(dict[str, Any], yaml.safe_load(CAPABILITIES_PATH.read_text(encoding="utf-8")))
    assert isinstance(result, dict)
    return cast(dict[str, Any], result["capabilities"])


def _value_at_path(resource: dict[str, Any], path: str) -> Any:
    value: Any = resource
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _contains_key(value: Any, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(_contains_key(child, key) for child in value.values())
    if isinstance(value, list):
        return any(_contains_key(child, key) for child in value)
    return False


def _contains_value(value: Any, expected: Any) -> bool:
    if value == expected:
        return True
    if isinstance(value, dict):
        return any(_contains_value(child, expected) for child in value.values())
    if isinstance(value, list):
        return any(_contains_value(child, expected) for child in value)
    return False


def _matches_rule(resource: dict[str, Any], rule: dict[str, Any]) -> bool:
    if "apiGroup" in rule:
        api_group = str(resource.get("apiVersion", "")).split("/", maxsplit=1)[0]
        if api_group != rule["apiGroup"]:
            return False
    if "kinds" in rule and resource.get("kind") not in rule["kinds"]:
        return False
    if "kind" in rule and resource.get("kind") != rule["kind"]:
        return False
    if "path" in rule and _value_at_path(resource, rule["path"]) != rule.get("equals"):
        return False
    if "containsKey" in rule and not _contains_key(resource, rule["containsKey"]):
        return False
    return "containsValue" not in rule or _contains_value(resource, rule["containsValue"])


def _matches_capability(resource: dict[str, Any], capability: dict[str, Any]) -> bool:
    return any(_matches_rule(resource, rule) for rule in capability["feature"].get("rules", []))


def _violations(
    manifests: list[dict[str, Any]],
    *,
    layer: str,
    matrix: dict[str, Any],
    site_type: str | None = None,
) -> list[str]:
    failures: list[str] = []
    for resource in manifests:
        kind = str(resource.get("kind", "Unknown"))
        name = str(resource.get("metadata", {}).get("name", "unnamed"))
        for capability_name, capability in matrix.items():
            if not _matches_capability(resource, capability):
                continue
            if site_type is None:
                statuses = {
                    site: site_values["status"] for site, site_values in capability["sites"].items()
                }
                unsupported = {site: status for site, status in statuses.items() if status != "ga"}
                if unsupported:
                    sites = ", ".join(
                        f"{site}={status}" for site, status in sorted(unsupported.items())
                    )
                    failures.append(
                        f"{layer}: {kind}/{name} uses capability {capability_name} "
                        f"outside GA on every site ({sites})"
                    )
            elif capability["sites"][site_type]["status"] != "ga":
                status = capability["sites"][site_type]["status"]
                failures.append(
                    f"{layer}: {kind}/{name} uses capability {capability_name} "
                    f"which is {status} on {site_type}"
                )
    return failures


def _manifest_roots(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        path.parent
        for path in root.rglob("kustomization.yaml")
        if "components" not in path.relative_to(root).parts
        and yaml.safe_load(path.read_text(encoding="utf-8")).get("kind") == "Kustomization"
    )


def _render(kustomize: str, path: Path) -> list[dict[str, Any]]:
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def _shared_roots() -> list[Path]:
    roots = [
        PLATFORM / "infrastructure",
        PLATFORM / "policies",
        ROOT / "deploy/base",
    ]
    return [root for root in roots if _manifest_roots(root)]


def _site_roots(site_type: str) -> list[Path]:
    roots = [
        *_manifest_roots(PLATFORM / "sites" / site_type),
        *_manifest_roots(ROOT / "deploy/overlays" / site_type),
    ]
    return roots


def test_capability_matrix_has_complete_site_support_and_features() -> None:
    matrix = _load_capabilities()
    assert set(matrix) == {
        "flux",
        "azure-policy",
        "azure-monitor",
        "workload-identity",
        "gateway-api",
        "load-balancer",
        "gpu",
        "storage-rwx",
        "secret-store",
        "key-vault-csi",
    }
    for capability in matrix.values():
        assert isinstance(capability["feature"]["description"], str)
        assert capability["feature"]["description"]
        assert set(capability["sites"]) == {"cloud", "azure-local"}
        for site in capability["sites"].values():
            assert site["status"] in VALID_STATUSES
            assert site["reference"]


def test_cloud_capability_scan_includes_model_serving_overlay() -> None:
    assert ROOT / "deploy/overlays/cloud/model-serving" in _site_roots("cloud")


def test_shared_layer_rejects_capability_not_ga_on_every_site() -> None:
    fixture_matrix = {
        "gateway-api": {
            "feature": {
                "rules": [{"apiGroup": "gateway.networking.k8s.io"}],
            },
            "sites": {
                "cloud": {"status": "ga"},
                "azure-local": {"status": "preview"},
            },
        }
    }
    fixture_manifest = {
        "apiVersion": "gateway.networking.k8s.io/v1",
        "kind": "Gateway",
        "metadata": {"name": "external"},
    }

    failures = _violations(
        [fixture_manifest],
        layer="deploy/base",
        matrix=fixture_matrix,
    )

    assert failures == [
        "deploy/base: Gateway/external uses capability gateway-api "
        "outside GA on every site (azure-local=preview)"
    ]


def test_site_overlay_accepts_capability_ga_for_that_site() -> None:
    fixture_matrix = {
        "gateway-api": {
            "feature": {
                "rules": [{"apiGroup": "gateway.networking.k8s.io"}],
            },
            "sites": {
                "cloud": {"status": "ga"},
                "azure-local": {"status": "preview"},
            },
        }
    }
    fixture_manifest = {
        "apiVersion": "gateway.networking.k8s.io/v1",
        "kind": "Gateway",
        "metadata": {"name": "external"},
    }

    assert (
        _violations(
            [fixture_manifest],
            layer="deploy/overlays/cloud",
            matrix=fixture_matrix,
            site_type="cloud",
        )
        == []
    )


def test_rendered_manifests_use_supported_capabilities() -> None:
    kustomize = require_tool("kustomize")
    matrix = _load_capabilities()
    failures: list[str] = []
    for root in _shared_roots():
        for render_root in _manifest_roots(root):
            relative = render_root.relative_to(ROOT).as_posix()
            failures.extend(
                _violations(
                    _render(kustomize, render_root),
                    layer=relative,
                    matrix=matrix,
                )
            )
    for site_type in matrix["flux"]["sites"]:
        for render_root in _site_roots(site_type):
            relative = render_root.relative_to(ROOT).as_posix()
            failures.extend(
                _violations(
                    _render(kustomize, render_root),
                    layer=relative,
                    matrix=matrix,
                    site_type=site_type,
                )
            )
    assert not failures, "\n".join(failures)
