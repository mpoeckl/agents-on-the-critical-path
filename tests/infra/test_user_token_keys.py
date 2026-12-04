"""Test Tier A user key deployment under section 12.5."""

import subprocess  # noqa: S404
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = {
    "USER_TOKEN_ISSUER": "urn:critical-path:tier-a:test-users",
    "USER_TOKEN_AUDIENCE": "urn:critical-path:tier-a:decision-api",
    "USER_TOKEN_JWKS_FILE": "/var/run/secrets/user-token-keys/jwks.json",
    "USER_UNIT_CLAIM": "unit",
    "USER_CLEARANCE_CLAIM": "clearance",
    "USER_RESTRICTIONS_CLAIM": "restrictions",
}


@pytest.mark.parametrize("overlay", ["cloud", "production", "pre-production"])
def test_overlay_user_keys(overlay: str) -> None:
    result = subprocess.run(  # noqa: S603
        [
            require_tool("kustomize"),
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(ROOT / "deploy/overlays" / overlay / "decision-service"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    resources = list(yaml.safe_load_all(result.stdout))
    assert not any(item["kind"] == "Secret" for item in resources)
    deployment = next(item for item in resources if item["kind"] == "Deployment")
    spec = deployment["spec"]["template"]["spec"]
    container = next(item for item in spec["containers"] if item["name"] == "decision-service")
    env = {item["name"]: item.get("value") for item in container["env"]}
    volumes = [item for item in spec["volumes"] if item["name"] == "user-token-keys"]
    mounts = [item for item in container["volumeMounts"] if item["name"] == "user-token-keys"]
    if overlay == "cloud":
        assert SETTINGS.items() <= env.items()
        assert volumes == [
            {
                "name": "user-token-keys",
                "secret": {
                    "secretName": "tier-a-user-token-keys",
                    "optional": True,
                    "defaultMode": 288,
                },
            }
        ]
        assert mounts == [
            {
                "name": "user-token-keys",
                "mountPath": "/var/run/secrets/user-token-keys",
                "readOnly": True,
            }
        ]
    else:
        assert not SETTINGS.keys() & env.keys()
        assert not volumes and not mounts
