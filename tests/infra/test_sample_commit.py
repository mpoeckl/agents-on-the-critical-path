"""Offline tests for the Tier A sample committer deployment."""

from __future__ import annotations

import json
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
TIER_A = ROOT / "deploy/overlays/cloud/tier-a-tests"
LOCAL_DATA = ROOT / "deploy/overlays/cloud/local-data"


def _render(kustomize: str, path: Path) -> list[dict[str, Any]]:
    output = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [document for document in yaml.safe_load_all(output) if document]


@pytest.fixture(scope="module")
def rendered() -> dict[str, list[dict[str, Any]]]:
    kustomize = require_tool("kustomize")
    return {
        "tier-a-tests": _render(kustomize, TIER_A),
        "local-data": _render(kustomize, LOCAL_DATA),
    }


def _cronjob(resources: list[dict[str, Any]], name: str) -> dict[str, Any]:
    matches = [
        item for item in resources if item["kind"] == "CronJob" and item["metadata"]["name"] == name
    ]
    assert len(matches) == 1
    return matches[0]


def _security(pod: dict[str, Any]) -> None:
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert {"name": "registry-pull"} in pod["imagePullSecrets"]
    assert not any("hostPath" in volume for volume in pod["volumes"])
    context = pod["securityContext"]
    assert context["runAsNonRoot"] and context["runAsUser"] == context["runAsGroup"] == 10001
    assert context["seccompProfile"] == {"type": "RuntimeDefault"}
    for container in pod.get("initContainers", []) + pod["containers"]:
        security = container["securityContext"]
        assert security["allowPrivilegeEscalation"] is False
        assert security["readOnlyRootFilesystem"] is True
        assert security["capabilities"]["drop"] == ["ALL"]
        assert not security.get("privileged", False)
        assert set(container["resources"]) == {"requests", "limits"}


def _quantities(value: str) -> float:
    if value.endswith("m"):
        return int(value[:-1]) / 1000
    if value.endswith("Gi"):
        return int(value[:-2]) * 1024
    if value.endswith("Mi"):
        return float(value[:-2])
    return float(value)


def test_tier_a_sample_commit_cronjob_security_environment_and_image(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    resources = rendered["tier-a-tests"]
    job = _cronjob(resources, "sample-commit")
    assert job["spec"]["suspend"] is True
    job_spec = job["spec"]["jobTemplate"]["spec"]
    assert job_spec["backoffLimit"] == 0
    assert job_spec["activeDeadlineSeconds"] == 300
    assert job_spec["ttlSecondsAfterFinished"] == 3600
    pod = job_spec["template"]["spec"]
    _security(pod)
    assert pod["serviceAccountName"] == "tier-a-tests"
    containers = pod["initContainers"] + pod["containers"]
    assert {container["image"] for container in containers} == {"${SITE_REGISTRY}/tier-a-tests"}
    main = pod["containers"][0]
    assert main["command"] == ["python", "-m", "tier_a.sample_commit"]
    environment = {entry["name"]: entry.get("value") for entry in main["env"]}
    assert environment["DEPLOYMENT_ENVIRONMENT"] == "tier-a"
    assert environment["SAMPLE_COMMIT_SERVER"] == "${SITE_SQL_ENDPOINT}"
    assert environment["SAMPLE_COMMIT_LOGIN"] == "tier-a-committer"
    assert environment["SAMPLE_COMMIT_PASSWORD_FILE"] == (
        "/var/run/secrets/sample-committer/password"  # noqa: S105
    )
    assert environment["SAMPLE_COMMIT_TOKEN_FILE"] == (
        "/var/run/secrets/tokens/committer/token"  # noqa: S105
    )
    assert environment["TIER_A_CA_FILE"] == "/var/run/decision-trust/ca.crt"
    assert not any(
        "serviceAccountToken" in str(volume) or "azure" in str(volume).lower()
        for volume in pod["volumes"]
    )
    assert any(
        "emptyDir" in volume and volume["name"] == "committer-token" for volume in pod["volumes"]
    )


def test_committer_provisioning_is_single_unit_and_fits_local_data_quota(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    resources = rendered["local-data"]
    job = _cronjob(resources, "tier-a-committer-provisioning")
    assert job["spec"]["suspend"] is True
    job_spec = job["spec"]["jobTemplate"]["spec"]
    assert job_spec["backoffLimit"] == 0
    assert job_spec["activeDeadlineSeconds"] == 600
    pod = job_spec["template"]["spec"]
    _security(pod)
    assert pod["serviceAccountName"] == "provisioning"
    assert pod["nodeSelector"] == {
        "${SITE_NODE_POOL_LABELS_SYSTEM_KEY}": "${SITE_NODE_POOL_LABELS_SYSTEM_VALUE}"
    }
    assert {container["image"] for container in pod["initContainers"] + pod["containers"]} == {
        "${SITE_REGISTRY}/decision-service"
    }

    specification = next(
        item
        for item in resources
        if item["kind"] == "ConfigMap" and "tier-a-committer.json" in item["data"]
    )
    document = json.loads(specification["data"]["tier-a-committer.json"])
    assert document["zone"] == "local"
    assert document["database"] == "critical_path"
    assert document["createDatabase"] is False
    assert "commitInterfaces" not in document
    assert [unit["unit"] for unit in document["units"]] == ["sample-committer"]
    assert document["units"][0]["writesAudit"] is False
    assert document["units"][0]["principal"]["login"] == "tier-a-committer"
    assert document["units"][0]["principal"]["passwordFile"] == (
        "/var/run/secrets/committer/password"
    )
    assert not any(item["kind"] == "Secret" for item in resources)

    quota = next(
        item["spec"]["hard"]
        for item in yaml.safe_load_all(
            (ROOT / "deploy/platform/sites/cloud/infrastructure/quotas.yaml").read_text()
        )
        if item["metadata"]["namespace"] == "local-data"
    )
    sql = next(
        item["spec"]["template"]["spec"]["containers"][0]
        for item in resources
        if item["kind"] == "StatefulSet"
    )
    for resource, quota_key in (
        ("requests", "cpu"),
        ("requests", "memory"),
        ("limits", "memory"),
    ):
        request = max(
            _quantities(container["resources"][resource][quota_key])
            for container in pod["initContainers"] + pod["containers"]
        )
        total = _quantities(sql["resources"][resource][quota_key]) + request
        assert total <= _quantities(quota[f"{resource}.{quota_key}"])


def test_only_test_overlays_contain_committer_resources(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    for resources in rendered.values():
        assert not any(item["kind"] == "Secret" for item in resources)

    contract = (ROOT / "infra/local-zone/contract.bicep").read_text(encoding="utf-8")
    allowed = set(re.findall(r"^\s+(SITE_[A-Z_]+):", contract, re.MULTILINE))
    for overlay in (TIER_A, LOCAL_DATA):
        contents = "\n".join(
            path.read_text(encoding="utf-8")
            for path in overlay.glob("*.yaml")
            if path.name in {"sample-commit.yaml", "committer-provisioning.yaml"}
        )
        assert set(re.findall(r"\$\{([^}]+)}", contents)) <= allowed

    for location in (
        ROOT / "deploy/base",
        ROOT / "deploy/overlays/production",
        ROOT / "deploy/overlays/pre-production",
    ):
        assert not any(
            "sample-commit" in path.read_text(encoding="utf-8")
            or "sample-committer" in path.read_text(encoding="utf-8")
            for path in location.rglob("*")
            if path.is_file()
        )
