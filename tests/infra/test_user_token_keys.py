"""Test Tier A user key deployment under section 12.5."""

import base64
import hashlib
import json
import os
import subprocess  # noqa: S404
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]
from critical_path.security.user_tokens import FileJwksKeySource, UserTokenValidator

from tests.infra.tools import require_tool
from tests.tier_a.user_tokens import AUDIENCE, ISSUER, mint_user_token

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = {
    "USER_TOKEN_ISSUER": ISSUER,
    "USER_TOKEN_AUDIENCE": AUDIENCE,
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


@pytest.fixture
def node_environment(tmp_path: Path) -> dict[str, str]:
    fake = tmp_path / "k3s"
    fake.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >>"$CALL_LOG"
printf '%s\\n' "$HOME" >>"$HOME_LOG"
if [[ " $* " == *" create secret "* ]]; then
  for arg in "$@"; do
    case "$arg" in
      --from-file=*)
        file="${arg#--from-file=}"
        name="${file%%=*}"
        path="${file#*=}"
        test -f "$path"
        cp "$path" "$CAPTURE/$name"
        printf '%s\\n' "$path" >>"$FILE_LOG"
        ;;
    esac
  done
  if [ "${FAIL_CREATE:-0}" = 1 ]; then exit 1; fi
  echo '{}'
elif [[ " $* " == *" label --local "* ]]; then
  cat
elif [[ " $* " == *" apply -f - "* ]]; then
  cat >/dev/null
elif [[ " $* " == *" delete secret tier-a-user-token-keys "* ]]; then
  rm -f "$CAPTURE/jwks.json"
elif [[ " $* " == *" exec "* ]]; then
  polls="$(cat "$CAPTURE/polls" 2>/dev/null || echo 0)"
  printf '%s' "$((polls + 1))" >"$CAPTURE/polls"
  if [ "$polls" -lt "${MOUNT_DELAY_POLLS:-0}" ] || [ "${MOUNT_NEVER:-0}" = 1 ]; then
    echo stale
  elif [ -f "$CAPTURE/jwks.json" ]; then
    cat "$CAPTURE/kid"; echo
  else
    echo absent
  fi
fi
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    kubectl = tmp_path / "kubectl"
    kubectl.write_text('#!/usr/bin/env bash\nexec k3s kubectl "$@"\n', encoding="utf-8")
    kubectl.chmod(0o755)
    kubeconfig = tmp_path / "runner.kubeconfig"
    kubeconfig.write_text("test\n", encoding="utf-8")
    return {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "TMPDIR": str(tmp_path),
        "HOME": str(tmp_path / "runner-home"),
        "HOME_LOG": str(tmp_path / "home-used"),
        "CALL_LOG": str(tmp_path / "calls"),
        "FILE_LOG": str(tmp_path / "files"),
        "CAPTURE": str(tmp_path),
        "CP_KUBECONFIG": str(kubeconfig),
        "CP_WORK_DIR": str(tmp_path / "work"),
        "CP_KEY_POLL_SECONDS": "0",
    }


def run_node_script(environment: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["/bin/bash", str(ROOT / "scripts/tier-a/user_token_keys.sh"), *args],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )


def test_node_create_and_remove(node_environment: dict[str, str], tmp_path: Path) -> None:
    created = run_node_script(node_environment, "create")
    assert created.returncode == 0
    assert created.stderr == ""
    assert (tmp_path / "home-used").read_text().splitlines()[-1] == str(tmp_path / "runner-home")
    assert len(created.stdout.splitlines()) == 1
    assert json.loads(created.stdout) == {"keys": "created", "mounted": True, "ready": True}
    assert (tmp_path / "work").stat().st_mode & 0o777 == 0o700
    calls = (tmp_path / "calls").read_text()
    assert "-n decision-service create secret generic tier-a-user-token-keys" in calls
    assert "-n tier-a-tests create secret generic tier-a-user-token-signing" in calls
    assert calls.count("critical-path/test-only=true") == 2
    assert "-n decision-service exec deploy/decision-service -c decision-service" in calls
    assert "rollout" not in calls
    paths = (tmp_path / "files").read_text().splitlines()
    assert len(paths) == 3 and all(not Path(path).exists() for path in paths)
    assert "PRIVATE KEY" not in created.stdout and '"keys": [' not in created.stdout
    jwk = json.loads((tmp_path / "jwks.json").read_text())["keys"][0]
    assert jwk["kid"] == (tmp_path / "kid").read_text()
    canonical = json.dumps(
        {name: jwk[name] for name in ("e", "kty", "n")}, separators=(",", ":"), sort_keys=True
    ).encode()
    expected_kid = base64.urlsafe_b64encode(hashlib.sha256(canonical).digest()).rstrip(b"=")
    assert jwk["kid"] == expected_kid.decode()
    token = mint_user_token(
        tmp_path, subject="person", roles=["HelloApprover"], unit="a", clearance="DC1"
    )
    validator = UserTokenValidator(
        issuer=ISSUER, audience=AUDIENCE, key_source=FileJwksKeySource(tmp_path / "jwks.json")
    )
    assert validator.validate(token).object_id == "person"

    removed = run_node_script(node_environment, "remove")
    assert removed.returncode == 0
    assert json.loads(removed.stdout) == {"keys": "removed", "mounted": True, "ready": True}
    calls = (tmp_path / "calls").read_text()
    assert "-n decision-service delete secret tier-a-user-token-keys --ignore-not-found" in calls
    assert "-n tier-a-tests delete secret tier-a-user-token-signing --ignore-not-found" in calls


def test_node_failure_cleans_private_files(
    node_environment: dict[str, str], tmp_path: Path
) -> None:
    node_environment["FAIL_CREATE"] = "1"
    result = run_node_script(node_environment, "create")
    assert result.returncode != 0
    assert result.stderr == ""
    assert json.loads(result.stdout) == {"error": "operation"}
    paths = (tmp_path / "files").read_text().splitlines()
    assert paths and all(not Path(path).exists() for path in paths)
    assert not list(tmp_path.glob("tmp.*"))


@pytest.mark.parametrize("args", [(), ("other",), ("create", "extra")])
def test_node_rejects_bad_arguments(
    node_environment: dict[str, str], tmp_path: Path, args: tuple[str, ...]
) -> None:
    result = run_node_script(node_environment, *args)
    assert result.returncode == 2
    assert json.loads(result.stdout) == {"error": "arguments"}
    assert result.stderr == ""
    assert not (tmp_path / "calls").exists()


def test_node_waits_until_the_service_mounts_the_new_keys(
    node_environment: dict[str, str], tmp_path: Path
) -> None:
    node_environment["MOUNT_DELAY_POLLS"] = "3"
    created = run_node_script(node_environment, "create")
    assert created.returncode == 0
    assert json.loads(created.stdout) == {"keys": "created", "mounted": True, "ready": True}
    assert (tmp_path / "polls").read_text() == "4"


def test_node_fails_when_the_keys_are_not_mounted_in_time(
    node_environment: dict[str, str], tmp_path: Path
) -> None:
    node_environment["MOUNT_NEVER"] = "1"
    node_environment["CP_KEY_WAIT_SECONDS"] = "0"
    created = run_node_script(node_environment, "create")
    assert created.returncode != 0
    assert json.loads(created.stdout) == {"error": "operation"}
    assert created.stderr == ""
    paths = (tmp_path / "files").read_text().splitlines()
    assert paths and all(not Path(path).exists() for path in paths)


def test_scripts_never_restart_deployments_that_flux_manages() -> None:
    # Flux reverts the restart annotation at its next reconciliation with a second rollout.
    for path in (ROOT / "scripts").rglob("*.sh"):
        assert "rollout restart" not in path.read_text(encoding="utf-8"), path
