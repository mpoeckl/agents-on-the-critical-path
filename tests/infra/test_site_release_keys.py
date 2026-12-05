"""Tests for the release keys that the site commands read back from Flux configurations."""

# ruff: noqa: S603, S607

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "scripts/azure-ops.d/_site.sh"
PLATFORM_KEY = "-----BEGIN PUBLIC KEY-----\nplatform\n-----END PUBLIC KEY-----\n"
RELEASE_KEY = "-----BEGIN PUBLIC KEY-----\nrelease\n-----END PUBLIC KEY-----\n"


def _configuration(name: str, url: str, key: str) -> dict[str, Any]:
    return {
        "name": name,
        "properties": {
            "ociRepository": {
                "url": url,
                "repositoryRef": {"tag": "abcdef0-42"},
                "verify": {"verificationConfig": {"cosign.pub": key}},
            }
        },
    }


def _twice(key: str) -> str:
    return base64.b64encode(base64.b64encode(key.encode())).decode()


def _read_release(
    tmp_path: Path,
    platform_key: str,
    release_key: str,
    deployed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    configurations = [
        _configuration("platform", "oci://registry.azurecr.io/releases/platform", platform_key),
        _configuration(
            "release-workflow-host", "oci://registry.azurecr.io/releases/local-zone", release_key
        ),
    ]
    listing = tmp_path / "configurations.json"
    listing.write_text(json.dumps(configurations), encoding="utf-8")
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
if [ "$1 $2 $3" = "stack group show" ]; then
  [ -n "$AZ_DEPLOYED" ] || exit 3
  printf '%s\\n' "$AZ_DEPLOYED"
else
  cat "$AZ_CONFIGURATIONS"
fi
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = {
        **os.environ,
        "AZ_CONFIGURATIONS": str(listing),
        "AZ_DEPLOYED": json.dumps(deployed) if deployed is not None else "",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; RG_SITE=rg-test; CP_RUN_ID=r1a2b3c; site_read_release',
            "bash",
            str(SITE),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_read_release_decodes_keys_that_the_flux_extension_keeps_base64_encoded(
    tmp_path: Path,
) -> None:
    release = _read_release(
        tmp_path,
        base64.b64encode(PLATFORM_KEY.encode()).decode(),
        base64.b64encode(RELEASE_KEY.encode()).decode(),
    )
    assert release["platformPublicKey"] == PLATFORM_KEY
    assert release["releasePublicKey"] == RELEASE_KEY
    assert release["platformArtefact"] == {"tag": "abcdef0-42"}


def test_read_release_keeps_keys_in_pem_form_and_other_values_unchanged(tmp_path: Path) -> None:
    release = _read_release(tmp_path, PLATFORM_KEY, "release-public-key")
    assert release["platformPublicKey"] == PLATFORM_KEY
    assert release["releasePublicKey"] == "release-public-key"


def test_read_release_takes_keys_from_the_release_of_the_last_stack_deployment(
    tmp_path: Path,
) -> None:
    deployed = {"platformPublicKey": PLATFORM_KEY, "releasePublicKey": RELEASE_KEY}
    release = _read_release(tmp_path, "masked-platform-key", "masked-release-key", deployed)
    assert release["platformPublicKey"] == PLATFORM_KEY
    assert release["releasePublicKey"] == RELEASE_KEY


def test_read_release_ignores_stack_keys_that_are_not_pem(tmp_path: Path) -> None:
    deployed = {"platformPublicKey": "masked", "releasePublicKey": _twice(RELEASE_KEY)}
    release = _read_release(tmp_path, _twice(PLATFORM_KEY), _twice(RELEASE_KEY), deployed)
    assert release["platformPublicKey"] == PLATFORM_KEY
    assert release["releasePublicKey"] == RELEASE_KEY


def test_flux_configurations_encode_the_keys_that_the_site_commands_decode() -> None:
    template = (ROOT / "infra/local-zone/modules/flux-configurations.bicep").read_text(
        encoding="utf-8"
    )
    assert "'cosign.pub': base64(platformPublicKey)" in template
    assert "'cosign.pub': base64(releasePublicKey)" in template
