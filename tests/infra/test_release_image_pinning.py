"""The release build pins every repository image of the cloud overlays to its digest."""

from __future__ import annotations

import re
import shutil
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "scripts/build/images.txt"
DIGEST = "sha256:" + "a" * 64
POD_TEMPLATES = {
    "Deployment": ("spec", "template", "spec"),
    "StatefulSet": ("spec", "template", "spec"),
    "DaemonSet": ("spec", "template", "spec"),
    "Job": ("spec", "template", "spec"),
    "CronJob": ("spec", "jobTemplate", "spec", "template", "spec"),
    "Pod": ("spec",),
}
PINNED = re.compile(r"^\$\{SITE_REGISTRY\}/[a-z0-9][a-z0-9./-]*@sha256:[0-9a-f]{64}$")


@pytest.fixture(scope="module")
def kustomize() -> str:
    return require_tool("kustomize")


def _image_names() -> list[str]:
    return [line.split()[0] for line in IMAGES.read_text(encoding="utf-8").splitlines() if line]


def _pod_specs(resource: dict[str, Any]) -> list[dict[str, Any]]:
    path = POD_TEMPLATES.get(resource.get("kind", ""))
    if path is None:
        return []
    value: Any = resource
    for key in path:
        value = (value or {}).get(key)
    return [value] if isinstance(value, dict) else []


def test_build_pins_every_repository_image_of_the_cloud_overlays(
    kustomize: str, tmp_path: Path
) -> None:
    # Copy the inputs as scripts/build/build-release.sh does, then pin each image of
    # scripts/build/images.txt in every overlay with the same kustomize command.
    work = tmp_path / "work"
    shutil.copytree(ROOT / "deploy/overlays/cloud", work / "deploy/overlays/cloud")
    shutil.copytree(ROOT / "deploy/base", work / "deploy/base")
    shutil.copytree(ROOT / "config", work / "config")
    overlays = sorted(
        path.parent for path in (work / "deploy/overlays/cloud").glob("*/kustomization.yaml")
    )
    assert overlays
    for name in _image_names():
        for overlay in overlays:
            subprocess.run(  # noqa: S603
                [kustomize, "edit", "set", "image", f"{name}=${{SITE_REGISTRY}}/{name}@{DIGEST}"],
                check=True,
                capture_output=True,
                cwd=overlay,
            )
    unpinned = []
    for overlay in overlays:
        rendered = subprocess.run(  # noqa: S603
            [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(overlay)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        for resource in (item for item in yaml.safe_load_all(rendered) if item):
            for pod in _pod_specs(resource):
                for container in pod.get("initContainers", []) + pod.get("containers", []):
                    if not PINNED.fullmatch(container["image"]):
                        unpinned.append(
                            f"{overlay.name}: {resource['kind']}/{resource['metadata']['name']} "
                            f"{container['name']} {container['image']}"
                        )
    assert not unpinned, "\n".join(unpinned)
