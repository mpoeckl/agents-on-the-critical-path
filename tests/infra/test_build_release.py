from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess  # noqa: S404
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "scripts/build/build-release.sh"
OPS = ROOT / "scripts/azure-ops.d/build-release.sh"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
VERSION = f"{COMMIT[:7]}-42"
REGISTRY = "crcp1234567890123456789.azurecr.io"
CLIENT_ID = "11111111-2222-3333-4444-555555555555"
PUBLIC_KEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2cmiU3mz6Tx5v2yUMqHmZk2G/hKR\n"
    "F3LruOwsAIgo8x+EwPmBsxEF9zVWcERVweEqf6yRXrTMVkTkqo9Q4NiMcg==\n"
    "-----END PUBLIC KEY-----\n"
)
UNITS = {
    "action-executor",
    "boundary-gateway",
    "connector-host",
    "decision-service",
    "evaluation-runner",
    "exchange-relay",
    "notification-service",
    "partner-exchange",
    "tier-a-tests",
    "tool-gateway",
    "workflow-host",
}


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize(
    ("version", "valid"),
    [
        ("abcdef0-42", True),
        ("abcdef0-202612231037", True),
        ("release_candidate-1", True),
        ("_" * 39, True),
        (".release", False),
        ("-release", False),
        ("release+1", False),
        ("1.2.3.4", False),
        ("x1.2.3.4y", False),
        ("eyJabcdefgh", False),
        ("12345678-1234-1234-1234-123456789abc", False),
        ("a" * 40, False),
    ],
)
def test_guest_release_version_validation_matches_library(
    tmp_path: Path, version: str, valid: bool
) -> None:
    tools = tmp_path / "tools"
    (tools / "bin").mkdir(parents=True)
    (tools / "versions.json").touch()
    marker = tmp_path / "reached-mktemp"
    _write_executable(tools / "bin" / "mktemp", '#!/bin/sh\n: >"$MARKER"\nexit 1\n')
    env = os.environ | {"CP_BUILD_TOOLS_DIR": str(tools), "MARKER": str(marker)}
    library = ROOT / "scripts/azure-ops.d/lib.sh"
    bash = require_tool("bash")
    result = subprocess.run(  # noqa: S603
        [bash, "-c", 'source "$1"; cp_release_version_valid "$2"', "bash", str(library), version],
        capture_output=True,
        check=False,
        env=env,
    )
    assert (result.returncode == 0) is valid
    scripts = [
        [
            str(BUILD),
            "https://example.com/owner/repo.git",
            COMMIT,
            version,
            REGISTRY,
            "vault-test",
            "release-key",
            "platform-key",
            CLIENT_ID,
        ],
        [
            str(ROOT / "scripts/build/read-summary.sh"),
            REGISTRY,
            version,
            CLIENT_ID,
            "site",
            f"oci://{REGISTRY}/releases/platform",
            f"oci://{REGISTRY}/releases/local-zone",
        ],
    ]
    for args in scripts:
        marker.unlink(missing_ok=True)
        subprocess.run([bash, *args], capture_output=True, check=False, env=env)  # noqa: S603
        assert marker.exists() is valid


def test_maximum_release_version_and_longest_suffix_fit_oci_tag() -> None:
    assert len("a" * 39 + "-admission-policy") <= 128


@pytest.fixture
def release_environment(tmp_path: Path) -> dict[str, Any]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    source = tmp_path / "source"
    shutil.copytree(
        ROOT,
        source,
        ignore=shutil.ignore_patterns(
            ".git", ".tools", ".venv", "node_modules", "__pycache__", ".pytest_cache"
        ),
    )
    tool_dir = tmp_path / "persistent-tools"
    (tool_dir / "bin").mkdir(parents=True)
    (tool_dir / "versions.json").write_text(
        json.dumps(
            {
                "docker.io": "24.0.5",
                "git": "1:2.43.0",
                "jq": "1.7.1",
                "azure-cli": "2.94.0",
                "cosign": "3.1.6",
                "flux": "2.10.1",
                "oras": "1.4.0",
                "kustomize": "5.8.3",
                "trivy": "0.77.0",
            }
        ),
        encoding="utf-8",
    )
    capture = tmp_path / "capture"
    capture.mkdir()
    log = tmp_path / "tool-calls.jsonl"

    fake_tool = "#!/usr/bin/env python3\n" + textwrap.dedent(
        r"""
        import hashlib
        import json
        import os
        import shutil
        import subprocess
        import sys
        from pathlib import Path

        name = Path(sys.argv[0]).name
        args = sys.argv[1:]
        log = Path(os.environ["FAKE_LOG"])
        with log.open("a", encoding="utf-8") as output:
            docker_config = os.environ.get("DOCKER_CONFIG")
            docker_config_mode = (
                Path(docker_config).stat().st_mode & 0o777
                if docker_config and Path(docker_config).is_dir()
                else None
            )
            output.write(
                json.dumps(
                    {
                        "tool": name,
                        "args": args,
                        "fail": os.environ.get("FAKE_FAIL_TOOL"),
                        "vulnerability": os.environ.get("FAKE_VULNERABILITY"),
                        "cosign_password": os.environ.get("COSIGN_PASSWORD"),
                        "cwd": os.getcwd(),
                        "docker_config": docker_config,
                        "docker_config_mode": docker_config_mode,
                    }
                )
                + "\n"
            )

        if os.environ.get("FAKE_FAIL_TOOL") == name:
            print(os.environ.get("FAKE_FAIL_MESSAGE", ""), file=sys.stderr)
            raise SystemExit(1)
        if name == "git":
            if args[0] == "init":
                destination = Path(args[-1])
                shutil.copytree(
                    os.environ["FAKE_SOURCE"],
                    destination,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".git", ".tools", ".venv", "__pycache__"),
                )
                (destination / ".fake-head").write_text(os.environ["FAKE_COMMIT"])
            elif args[:3] == ["-C", args[1], "remote"]:
                pass
            elif args[:3] == ["-C", args[1], "fetch"]:
                pass
            elif args[:3] == ["-C", args[1], "checkout"]:
                pass
            elif args[:3] == ["-C", args[1], "rev-parse"]:
                print((Path(args[1]) / ".fake-head").read_text())
            raise SystemExit(0)
        if name == "docker":
            if args[0] == "login":
                config = Path(os.environ.get("DOCKER_CONFIG", ""))
                if not config.is_dir() or config.stat().st_mode & 0o777 != 0o700:
                    raise SystemExit(1)
            if args[:2] == ["image", "inspect"]:
                reference = args[-1]
                repository = reference.split("/", 1)[1].split(":", 1)[0]
                digest = hashlib.sha256(repository.encode()).hexdigest()
                print(f"{os.environ['FAKE_REGISTRY']}/{repository}@sha256:{digest}")
            raise SystemExit(0)
        if name == "trivy":
            output = Path(args[args.index("--output") + 1])
            if args[args.index("--format") + 1] == "spdx-json":
                output.write_text(json.dumps({"spdxVersion": "SPDX-2.3"}))
            else:
                vulnerabilities = [
                    {"Severity": "HIGH", "VulnerabilityID": f"HIGH-{index}"}
                    for index in range(120)
                ]
                vulnerabilities += [
                    {"Severity": "MEDIUM", "VulnerabilityID": f"MEDIUM-{index}"}
                    for index in range(240)
                ]
                vulnerabilities += [
                    {"Severity": "LOW", "VulnerabilityID": f"LOW-{index}"}
                    for index in range(110)
                ]
                if os.environ.get("FAKE_VULNERABILITY") == "critical":
                    vulnerabilities.append(
                        {
                            "VulnerabilityID": "CVE-2099-1234",
                            "Severity": "CRITICAL",
                            "FixedVersion": "1.2.3",
                        }
                    )
                output.write_text(json.dumps({"Results": [{"Vulnerabilities": vulnerabilities}]}))
            raise SystemExit(0)
        if name == "cosign":
            if args[0] == "public-key":
                print(os.environ["FAKE_PUBLIC_KEY"], end="")
            elif args[0] == "generate-key-pair":
                if args[1] != "--output-key-prefix" or len(args) != 3:
                    raise SystemExit("unknown cosign generate-key-pair option")
                if os.environ.get("COSIGN_PASSWORD") != "":
                    raise SystemExit("COSIGN_PASSWORD must be empty")
                prefix = Path(args[args.index("--output-key-prefix") + 1])
                prefix.with_suffix(".key").write_text("private", encoding="utf-8")
                prefix.with_suffix(".pub").write_text("public", encoding="utf-8")
                Path(os.environ["FAKE_CAPTURE_KEY"]).write_text(
                    json.dumps(
                        {
                            "path": str(prefix.parent),
                            "mode": prefix.parent.stat().st_mode & 0o777,
                        }
                    )
                )
                if os.environ.get("FAKE_FAIL_INVALID_SIGN") == "generate":
                    raise SystemExit(1)
            elif args[0] == "sign" and "--key" in args and "invalid-key" in args[
                args.index("--key") + 1
            ]:
                allowed = {
                    "--yes",
                    "--use-signing-config=false",
                    "--new-bundle-format=false",
                    "--tlog-upload=false",
                    "--key",
                    args[args.index("--key") + 1],
                }
                if any(arg.startswith("-") and arg not in allowed for arg in args):
                    raise SystemExit("unknown cosign sign option")
                if os.environ.get("COSIGN_PASSWORD") != "":
                    raise SystemExit("COSIGN_PASSWORD must be empty")
                key = Path(args[args.index("--key") + 1])
                Path(os.environ["FAKE_CAPTURE_KEY"]).write_text(
                    json.dumps({"path": str(key.parent), "mode": key.parent.stat().st_mode & 0o777})
                )
                if os.environ.get("FAKE_FAIL_INVALID_SIGN") == "sign":
                    raise SystemExit(1)
            raise SystemExit(0)
        if name == "az":
            if any("expose-token" in arg for arg in args):
                attempts = sum(
                    1
                    for line in log.read_text(encoding="utf-8").splitlines()
                    if (call := json.loads(line))["tool"] == "az"
                    and "--expose-token" in call["args"]
                )
                if attempts <= int(os.environ.get("FAKE_REGISTRY_REFUSALS", "0")):
                    print("registry login refused", file=sys.stderr)
                    raise SystemExit(1)
                print("fake-registry-token")
            raise SystemExit(0)
        if name == "sleep":
            raise SystemExit(0)
        if name == "getent":
            print("10.0.0.1 STREAM registry")
            raise SystemExit(0)
        if name == "curl":
            raise SystemExit(0)
        if name == "flux":
            reference = args[2]
            destination = Path(os.environ["FAKE_CAPTURE"])
            target = destination / (
                "platform"
                if "/platform:" in reference
                else "invalid-release"
                if reference.endswith("-invalid")
                else "admission-image"
                if reference.endswith("-admission-image")
                else "admission-policy"
                if reference.endswith("-admission-policy")
                else "release"
            )
            source_path = Path(
                next(value.split("=", 1)[1] for value in args if value.startswith("--path="))
            )
            shutil.copytree(source_path, target, dirs_exist_ok=True)
            raise SystemExit(0)
        if name == "oras":
            if args[0] == "login":
                config = Path(os.environ.get("DOCKER_CONFIG", ""))
                if not config.is_dir() or config.stat().st_mode & 0o777 != 0o700:
                    raise SystemExit(1)
            elif args[0] == "manifest":
                print(json.dumps({"digest": "sha256:" + "a" * 64}))
            elif args[0] == "push":
                attachment = Path(args[2].split(":", 1)[0])
                if attachment.is_absolute():
                    raise SystemExit(1)
                attachment = Path.cwd() / attachment
                shutil.copy2(attachment, Path(os.environ["FAKE_CAPTURE"]) / "summary.json")
            elif args[0] == "pull":
                output = Path(args[args.index("--output") + 1])
                shutil.copy2(os.environ["FAKE_SUMMARY"], output / "summary.json")
            raise SystemExit(0)
        if name == "kustomize":
            command = [os.environ["REAL_KUSTOMIZE"], *args]
            raise SystemExit(subprocess.run(command, check=False).returncode)
        raise SystemExit(f"unexpected fake command: {name}")
        """
    )
    for tool in ("az", "git", "docker", "trivy", "cosign", "flux", "oras", "kustomize"):
        _write_executable(fake_bin / tool, fake_tool)

    return {
        "tmp": tmp_path,
        "fake_bin": fake_bin,
        "source": source,
        "tool_dir": tool_dir,
        "capture": capture,
        "log": log,
        "env": {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "CP_BUILD_TOOLS_DIR": str(tool_dir),
            "FAKE_SOURCE": str(source),
            "FAKE_COMMIT": COMMIT,
            "FAKE_LOG": str(log),
            "FAKE_CAPTURE": str(capture),
            "FAKE_CAPTURE_KEY": str(tmp_path / "generated-key-directory"),
            "FAKE_REGISTRY": REGISTRY,
            "FAKE_PUBLIC_KEY": PUBLIC_KEY,
            "REAL_KUSTOMIZE": require_tool("kustomize"),
        },
    }


def _run_build(
    release_environment: dict[str, Any],
    *,
    vulnerability: bool = False,
    exception: str | None = None,
    add_two_images: bool = False,
    fail_tool: str | None = None,
) -> subprocess.CompletedProcess[str]:
    environment = release_environment["env"].copy()
    if vulnerability:
        environment["FAKE_VULNERABILITY"] = "critical"
    if fail_tool:
        environment["FAKE_FAIL_TOOL"] = fail_tool
    exceptions_path = release_environment["source"] / "scripts/build/vulnerability-exceptions.yaml"
    if exception is not None:
        exceptions_path.write_text(exception, encoding="utf-8")
    if add_two_images:
        image_file = release_environment["source"] / "scripts/build/images.txt"
        image_file.write_text(
            image_file.read_text(encoding="utf-8")
            + "tier-a-test-one src/services/Dockerfile decision-service\n"
            + "tier-a-test-two src/services/Dockerfile decision-service\n",
            encoding="utf-8",
        )
    bash = shutil.which("bash")
    assert bash is not None
    return subprocess.run(  # noqa: S603
        [
            bash,
            str(BUILD),
            "https://github.com/mpoeckl/agents-on-the-critical-path.git",
            COMMIT,
            VERSION,
            REGISTRY,
            "sample-vault",
            "release-signing",
            "platform-signing",
            CLIENT_ID,
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=120,
    )


def _calls(release_environment: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in release_environment["log"].read_text(encoding="utf-8").splitlines()
    ]


def _fake_registry_path(release_environment: dict[str, Any]) -> None:
    fake_bin = release_environment["fake_bin"]
    for tool in ("sleep", "getent", "curl"):
        shutil.copy2(fake_bin / "az", fake_bin / tool)


def test_registry_login_retries_before_logging_in_clients(
    release_environment: dict[str, Any],
) -> None:
    _fake_registry_path(release_environment)
    release_environment["env"].update(
        FAKE_REGISTRY_REFUSALS="1", CP_REGISTRY_LOGIN_ATTEMPTS="5", CP_REGISTRY_LOGIN_PAUSE="0"
    )
    result = _run_build(release_environment)
    assert result.returncode == 0, result.stderr + result.stdout
    calls = _calls(release_environment)
    assert len([call for call in calls if "--expose-token" in call["args"]]) == 2
    assert [call["args"] for call in calls if call["tool"] == "sleep"] == [["0"]]
    client_logins = [
        call["tool"]
        for call in calls
        if call["tool"] in {"docker", "oras"} and call["args"][0] == "login"
    ]
    assert client_logins == ["docker", "oras"]


@pytest.mark.parametrize(
    ("attempts", "pause", "expected_pause"),
    [("5", "0", "0"), ("0", "invalid", "20"), ("invalid", "1000", "20")],
)
def test_registry_login_failure_reports_state_and_uses_validated_settings(
    release_environment: dict[str, Any], attempts: str, pause: str, expected_pause: str
) -> None:
    _fake_registry_path(release_environment)
    release_environment["env"].update(
        FAKE_REGISTRY_REFUSALS="5",
        CP_REGISTRY_LOGIN_ATTEMPTS=attempts,
        CP_REGISTRY_LOGIN_PAUSE=pause,
    )
    result = _run_build(release_environment)
    assert result.returncode != 0
    lines = result.stdout.splitlines()
    assert lines[-1] == "build-release: login failed"
    assert lines[-4:-1] == [
        "build-release: | registry login server resolves: private",
        "build-release: | registry login server answers HTTPS: yes",
        "build-release: | registry login attempts: 5",
    ]
    assert len([line for line in lines if line.startswith("build-release: | ")]) == 5
    calls = _calls(release_environment)
    assert len([call for call in calls if "--expose-token" in call["args"]]) == 5
    assert [call["args"] for call in calls if call["tool"] == "sleep"] == [[expected_pause]] * 4
    assert not any(
        call["tool"] in {"docker", "oras"} and call["args"][0] == "login" for call in calls
    )


def test_builds_scans_attests_and_signs_each_image_and_both_artefacts(
    release_environment: dict[str, Any],
) -> None:
    result = _run_build(release_environment)
    assert result.returncode == 0, result.stderr + result.stdout
    receipt = json.loads(next(line for line in result.stdout.splitlines() if line.startswith("{")))
    summary = json.loads((release_environment["capture"] / "summary.json").read_text())
    assert summary["version"] == VERSION
    assert summary["commit"] == COMMIT
    assert set(summary["images"]) == UNITS
    assert set(summary["scan"]) == UNITS
    assert summary["platformPublicKey"] == PUBLIC_KEY
    assert summary["releasePublicKey"] == PUBLIC_KEY
    assert len(summary["thirdPartySigned"]) == 5
    assert summary["scan"]["workflow-host"] == {
        "CRITICAL": 0,
        "HIGH": 120,
        "MEDIUM": 240,
        "LOW": 110,
        "UNKNOWN": 0,
    }
    assert summary["platformArtefact"]["digest"].startswith("sha256:")
    assert summary["releaseArtefact"]["digest"].startswith("sha256:")
    assert summary["invalidReleaseArtefact"]["tag"] == f"{VERSION}-invalid"
    assert summary["invalidReleaseArtefact"]["digest"].startswith("sha256:")
    assert summary["admissionProbeArtefacts"] == {
        "image": {"tag": f"{VERSION}-admission-image", "digest": "sha256:" + "a" * 64},
        "policy": {"tag": f"{VERSION}-admission-policy", "digest": "sha256:" + "a" * 64},
    }
    summary_push = next(
        call
        for call in _calls(release_environment)
        if call["tool"] == "oras" and call["args"][0] == "push"
    )
    assert not Path(summary_push["args"][2].split(":", 1)[0]).is_absolute()
    assert Path(summary_push["cwd"]) == Path(summary_push["docker_config"]).parent
    assert receipt["images"] == dict.fromkeys(UNITS)
    assert receipt["scan"]["workflow-host"] == [0, 120, 240, 110, 0]
    assert "sha256:" not in json.dumps(receipt)
    assert receipt["admissionProbeArtefacts"] == {
        "image": {"tag": f"{VERSION}-admission-image"},
        "policy": {"tag": f"{VERSION}-admission-policy"},
    }
    invalid_push = next(
        call
        for call in _calls(release_environment)
        if call["tool"] == "flux"
        and call["args"][0:2] == ["push", "artifact"]
        and call["args"][2].endswith(f":{VERSION}-invalid")
    )
    assert (
        "--source=https://github.com/mpoeckl/agents-on-the-critical-path.git"
        in invalid_push["args"]
    )
    assert "--revision=" + COMMIT in invalid_push["args"]
    invalid_marker = yaml.safe_load(
        (
            release_environment["capture"] / "invalid-release/release-check/resources.yaml"
        ).read_text()
    )
    assert invalid_marker["data"]["version"] == f"{VERSION}-invalid"
    admission_image = release_environment["capture"] / "admission-image"
    image_marker = yaml.safe_load((admission_image / "release-check/resources.yaml").read_text())
    assert image_marker["data"]["version"] == f"{VERSION}-admission-image"
    image_kustomization = yaml.safe_load(
        (admission_image / "release-check/kustomization.yaml").read_text()
    )
    assert image_kustomization["resources"] == ["admission-probe.yaml", "resources.yaml"]
    assert image_kustomization["sortOptions"] == {"order": "fifo"}
    probe = yaml.safe_load((admission_image / "release-check/admission-probe.yaml").read_text())
    container = probe["spec"]["containers"][0]
    assert probe["metadata"]["namespace"] == "release-check"
    assert container["image"] == (
        "${SITE_REGISTRY}/decision-service@"
        + summary["images"]["decision-service"].rsplit("@", 1)[-1]
    )
    assert probe["spec"]["automountServiceAccountToken"] is False
    assert probe["spec"]["restartPolicy"] == "Never"
    assert probe["spec"]["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
        "runAsNonRoot": True,
        "runAsUser": 10001,
    }
    assert "limits" in container["resources"]

    admission_policy = release_environment["capture"] / "admission-policy"
    policy_marker = yaml.safe_load((admission_policy / "release-check/resources.yaml").read_text())
    assert policy_marker["data"]["version"] == f"{VERSION}-admission-policy"
    policy_kustomization = yaml.safe_load(
        (admission_policy / "release-check/kustomization.yaml").read_text()
    )
    assert policy_kustomization["resources"] == ["admission-policy.yaml", "resources.yaml"]
    assert policy_kustomization["sortOptions"] == {"order": "fifo"}
    policy = yaml.safe_load((admission_policy / "release-check/admission-policy.yaml").read_text())
    assert policy["kind"] == "ValidatingPolicy"
    assert policy["metadata"]["name"] == "restrict-unit-images"
    assert policy["spec"]["validationActions"] == ["Audit"]
    source_policy = next(
        document
        for document in yaml.safe_load_all(
            (
                release_environment["source"] / "deploy/platform/policies/admission/policies.yaml"
            ).read_text()
        )
        if document
        and document["kind"] == "ValidatingPolicy"
        and document["metadata"]["name"] == "restrict-unit-images"
    )
    source_policy["spec"]["validationActions"] = ["Audit"]
    assert policy == source_policy
    for tag in ("admission-image", "admission-policy"):
        artefact_name = "image" if tag == "admission-image" else "policy"
        reference = (
            f"{REGISTRY}/releases/local-zone@"
            f"{summary['admissionProbeArtefacts'][artefact_name]['digest']}"
        )
        assert any(
            call["tool"] == "cosign"
            and call["args"][0] == "sign"
            and call["args"][-1] == reference
            and call["args"][call["args"].index("--key") + 1]
            == "azurekms://sample-vault.vault.azure.net/release-signing"
            for call in _calls(release_environment)
        )
    invalid_calls = [
        call
        for call in _calls(release_environment)
        if call["tool"] == "cosign"
        and call["args"][0] in {"generate-key-pair", "sign"}
        and ("invalid-key" in " ".join(call["args"]) or call["args"][0] == "generate-key-pair")
    ]
    assert any(
        call["args"][0] == "generate-key-pair" and call["cosign_password"] == ""
        for call in invalid_calls
    )
    assert any(
        call["args"][0] == "sign"
        and call["cosign_password"] == ""
        and all(
            flag in call["args"]
            for flag in (
                "--use-signing-config=false",
                "--new-bundle-format=false",
                "--tlog-upload=false",
            )
        )
        for call in invalid_calls
    )
    key_directory = Path(release_environment["env"]["FAKE_CAPTURE_KEY"])
    key_info = json.loads(key_directory.read_text())
    assert key_info["mode"] == 0o700
    key_directory = Path(key_info["path"])
    assert not key_directory.exists()
    assert not key_directory.parent.exists()
    assert all(len(line.encode()) < 3500 for line in result.stdout.splitlines())

    calls = _calls(release_environment)
    login_calls = [
        call
        for call in calls
        if (call["tool"] == "docker" and call["args"][0] == "login")
        or (call["tool"] == "oras" and call["args"][0] == "login")
    ]
    assert login_calls
    assert all(
        call["docker_config_mode"] == 0o700
        and Path(call["docker_config"]).name == "docker"
        and Path(call["docker_config"]).parent.name.startswith("release.")
        and Path(call["docker_config"]).is_relative_to(release_environment["tool_dir"])
        for call in login_calls
    )
    for unit in UNITS:
        assert any(
            call["tool"] == "docker"
            and call["args"][0] == "build"
            and f"SERVICE={unit}" in call["args"]
            for call in calls
        )
        assert (
            sum(call["tool"] == "trivy" and unit in " ".join(call["args"]) for call in calls) == 2
        )
        image_ref = summary["images"][unit]
        assert any(
            call["tool"] == "cosign"
            and call["args"][0] == "sign"
            and image_ref in call["args"]
            and "release-signing" in " ".join(call["args"])
            for call in calls
        )
        assert any(
            call["tool"] == "cosign"
            and call["args"][0] == "attest"
            and "--type" in call["args"]
            and "spdxjson" in call["args"]
            and image_ref in call["args"]
            and all(
                flag in call["args"]
                for flag in (
                    "--use-signing-config=false",
                    "--new-bundle-format=false",
                    "--tlog-upload=false",
                )
            )
            for call in calls
        )

    assert any(
        call["tool"] == "cosign"
        and call["args"][0] == "sign"
        and all(
            flag in call["args"]
            for flag in (
                "--use-signing-config=false",
                "--new-bundle-format=false",
                "--tlog-upload=false",
            )
        )
        and "platform-signing" in " ".join(call["args"])
        and "/releases/platform@" in " ".join(call["args"])
        for call in calls
    )
    platform = release_environment["capture"] / "platform"
    assert (platform / "policies/admission/release-public-key.pem").read_text() == PUBLIC_KEY
    platform_policies = yaml.safe_load_all((platform / "policies/resources.yaml").read_text())
    image_policy = next(
        document
        for document in platform_policies
        if document and document["kind"] == "ImageValidatingPolicy"
    )
    assert image_policy["spec"]["attestors"][0]["cosign"]["key"]["data"] == PUBLIC_KEY
    for mode in ("direct", "proxy"):
        directory = platform / "egress" / mode
        result = subprocess.run(  # noqa: S603
            [require_tool("kustomize"), "build", str(directory)],
            capture_output=True,
            text=True,
            check=True,
        )
        policies = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
        assert {policy["metadata"]["namespace"] for policy in policies} == (
            {"boundary-gateway", "model-serving", "telemetry-collector"}
            if mode == "proxy"
            else set()
        )
    for site, prefix in (
        ("cloud", platform),
        ("azure-local", platform / "azure-local"),
        ("azure-local-test", platform / "azure-local-test"),
    ):
        rendered: dict[str, list[dict[str, Any]]] = {}
        for directory in ("infrastructure", "policies", "egress/direct", "egress/proxy"):
            path = prefix / directory
            kustomization = yaml.safe_load((path / "kustomization.yaml").read_text())
            result = subprocess.run(  # noqa: S603
                [require_tool("kustomize"), "build", str(path)],
                capture_output=True,
                text=True,
                check=True,
            )
            rendered[directory] = [item for item in yaml.safe_load_all(result.stdout) if item]
            assert kustomization["resources"] == (["resources.yaml"] if rendered[directory] else [])
        infrastructure = rendered["infrastructure"]
        gateway = next(
            item
            for item in infrastructure
            if item["kind"] == "HelmRelease" and item["metadata"]["name"] == "istio-ingressgateway"
        )
        service = gateway["spec"]["values"]["service"]
        if site == "cloud":
            assert "loadBalancerClass" not in service
        else:
            assert service["loadBalancerClass"] == "${SITE_LOAD_BALANCER_CLASS}"
        namespaces = {
            item["metadata"]["name"] for item in infrastructure if item["kind"] == "Namespace"
        }
        assert ("tier-a-tests" in namespaces) == (site != "azure-local")
        if site == "azure-local":
            assert "tier-a-tests" not in json.dumps(rendered)
            assert "model-serving" not in namespaces
        image_policy = next(
            item for item in rendered["policies"] if item["kind"] == "ImageValidatingPolicy"
        )
        assert image_policy["spec"]["attestors"][0]["cosign"]["key"]["data"] == PUBLIC_KEY
    assert any(
        call["tool"] == "cosign"
        and call["args"][0] == "sign"
        and "/releases/local-zone@" in " ".join(call["args"])
        for call in calls
    )


def test_cluster_artefacts_carry_a_classic_signature_and_a_bundle(
    release_environment: dict[str, Any],
) -> None:
    result = _run_build(release_environment)
    assert result.returncode == 0, result.stderr + result.stdout
    summary = json.loads((release_environment["capture"] / "summary.json").read_text())
    signatures = [
        call["args"]
        for call in _calls(release_environment)
        if call["tool"] == "cosign" and call["args"][0] == "sign"
    ]
    # The fake registry answers one digest for every artefact, so the calls are counted by
    # key and repository: the platform artefact, the release, the two admission probes and
    # the invalid copy each carry one classic signature and one bundle.
    expected = {
        ("platform-signing", "/releases/platform@sha256:"): 1,
        ("release-signing", "/releases/local-zone@sha256:"): 3,
        ("invalid-key", "/releases/local-zone@sha256:"): 1,
    }
    for (key, repository), count in expected.items():
        calls = [
            args
            for args in signatures
            if key in args[args.index("--key") + 1] and repository in args[-1]
        ]
        classic = [args for args in calls if "--new-bundle-format=false" in args]
        assert (len(classic), len(calls)) == (count, 2 * count), (key, repository)
        assert all("--use-signing-config=false" in args for args in calls)
        assert all("--tlog-upload=false" in args for args in calls)
    for image_ref in summary["images"].values():
        assert all("--new-bundle-format=false" in args for args in signatures if image_ref in args)


def test_release_renders_namespaces_digest_pins_and_job_annotation(
    release_environment: dict[str, Any],
) -> None:
    result = _run_build(release_environment)
    assert result.returncode == 0, result.stderr + result.stdout
    summary = json.loads((release_environment["capture"] / "summary.json").read_text())
    release = release_environment["capture"] / "release"
    site = (release_environment["source"] / "infra/sites/cloud/main.bicep").read_text()
    namespace_block = site.split("applicationNamespaces: [", 1)[1].split("]", 1)[0]
    namespaces = set(__import__("re").findall(r"'([a-z0-9-]+)'", namespace_block))
    overlay_namespaces = {
        path.name
        for path in (release_environment["source"] / "deploy/overlays/cloud").iterdir()
        if (path / "kustomization.yaml").is_file()
    }
    assert set(path.name for path in release.iterdir() if path.is_dir()) == (
        namespaces | overlay_namespaces
    )
    for namespace in namespaces | overlay_namespaces:
        assert (release / namespace / "kustomization.yaml").is_file()
    marker = yaml.safe_load((release / "release-check/resources.yaml").read_text())
    assert marker["kind"] == "ConfigMap"
    assert marker["metadata"]["name"] == "release-marker"
    assert marker["metadata"]["namespace"] == "release-check"
    assert marker["data"]["version"] == VERSION
    tier_a = list(
        yaml.safe_load_all((release / "tier-a-tests/resources.yaml").read_text(encoding="utf-8"))
    )
    test_job = next(item for item in tier_a if item and item.get("kind") == "Job")
    assert test_job["metadata"]["name"] == "tier-a-tests-${SITE_TEST_RUN}"
    assert test_job["spec"]["activeDeadlineSeconds"] == 900
    assert test_job["spec"]["ttlSecondsAfterFinished"] == 3600

    local_data = list(
        yaml.safe_load_all((release / "local-data/resources.yaml").read_text(encoding="utf-8"))
    )
    provisioning = next(item for item in local_data if item and item.get("kind") == "Job")
    pod_annotations = provisioning["spec"]["template"]["metadata"]["annotations"]
    assert pod_annotations["critical-path/release"] == VERSION
    external_data = [
        item
        for item in yaml.safe_load_all(
            (release / "local-data-external/resources.yaml").read_text(encoding="utf-8")
        )
        if item
    ]
    assert {(item["kind"], item["metadata"]["namespace"]) for item in external_data} == {
        ("ConfigMap", "local-data"),
        ("CronJob", "local-data"),
        ("Job", "local-data"),
    }
    external_job = next(item for item in external_data if item["kind"] == "Job")
    assert (
        external_job["spec"]["template"]["metadata"]["annotations"]["critical-path/release"]
        == VERSION
    )

    references = {
        container["image"]
        for document in local_data + external_data
        if document
        for pod_spec in (
            document.get("spec", {}).get("template", {}).get("spec", {}),
            document.get("spec", {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("spec", {}),
        )
        for container in pod_spec.get("containers", []) + pod_spec.get("initContainers", [])
    }
    for unit, image in summary["images"].items():
        if any(f"/{unit}@" in reference for reference in references):
            assert image.rsplit("@", 1)[-1] in {
                reference.rsplit("@", 1)[-1] for reference in references
            }
    external_images = {
        container["image"]
        for document in external_data
        for pod_spec in (
            document.get("spec", {}).get("template", {}).get("spec", {}),
            document.get("spec", {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("spec", {}),
        )
        for container in pod_spec.get("containers", []) + pod_spec.get("initContainers", [])
    }
    assert external_images
    assert all("@sha256:" in image for image in external_images)
    assert all(
        "@sha256:" in image
        for image in references
        if "/thirdparty/" in image or image.rsplit("/", 1)[-1].split("@")[0] in UNITS
    )


def test_collector_third_party_image_is_signed(release_environment: dict[str, Any]) -> None:
    result = _run_build(release_environment)
    assert result.returncode == 0, result.stderr + result.stdout
    release = release_environment["capture"] / "release" / "telemetry-collector"
    resources = [
        item
        for item in yaml.safe_load_all((release / "resources.yaml").read_text(encoding="utf-8"))
        if item
    ]
    deployment = next(item for item in resources if item["kind"] == "Deployment")
    image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
    expected = (
        "${SITE_REGISTRY}/thirdparty/opentelemetry-collector-contrib@"
        "sha256:3e18fe04181de50bdd72e23ad4a4d6214b54351e63d496f1c58127cc4541ad7f"
    )
    assert image == expected
    sign_calls = [
        call["args"][-1]
        for call in _calls(release_environment)
        if call["tool"] == "cosign" and call["args"][0] == "sign"
    ]
    signed_image = (
        f"{REGISTRY}/thirdparty/opentelemetry-collector-contrib@{expected.rsplit('@', 1)[1]}"
    )
    assert signed_image in sign_calls


def test_prepare_release_requires_one_unreleased_marker(
    release_environment: dict[str, Any],
) -> None:
    marker = (
        release_environment["source"] / "deploy/overlays/cloud/release-check/release-marker.yaml"
    )
    marker.write_text(
        marker.read_text(encoding="utf-8") + "  version: unreleased\n", encoding="utf-8"
    )
    result = _run_build(release_environment)
    assert result.returncode != 0
    assert result.stdout.splitlines()[-1] == "build-release: prepare release artefact failed"
    assert not (release_environment["capture"] / "summary.json").exists()


def test_fixable_critical_vulnerability_requires_a_current_reasoned_exception(
    release_environment: dict[str, Any],
) -> None:
    rejected = _run_build(release_environment, vulnerability=True)
    assert rejected.returncode != 0
    assert rejected.stdout.splitlines()[-1] == ("build-release: scan and bill of materials failed")
    assert "summary" not in rejected.stdout

    accepted = _run_build(
        release_environment,
        vulnerability=True,
        exception=(
            "exceptions:\n"
            "  - vulnerability: CVE-2099-1234\n"
            "    reason: Reviewed mitigation while upstream publishes a fix.\n"
            "    expires: 2099-12-31\n"
        ),
    )
    assert accepted.returncode == 0, accepted.stderr + accepted.stdout

    expired = _run_build(
        release_environment,
        vulnerability=True,
        exception=(
            "exceptions:\n"
            "  - vulnerability: CVE-2099-1234\n"
            "    reason: Expired test exception.\n"
            "    expires: 2000-01-01\n"
        ),
    )
    assert expired.returncode != 0


def test_failed_build_step_has_no_summary_and_twelve_images_fit(
    release_environment: dict[str, Any],
) -> None:
    failed = _run_build(release_environment, fail_tool="trivy")
    assert failed.returncode != 0
    assert failed.stdout.splitlines()[-1] == ("build-release: scan and bill of materials failed")
    assert not (release_environment["capture"] / "summary.json").exists()

    result = _run_build(release_environment, add_two_images=True)
    assert result.returncode == 0, result.stderr + result.stdout
    summary_line = next(line for line in result.stdout.splitlines() if line.startswith("{"))
    receipt = json.loads(summary_line)
    full_summary = json.loads(
        (release_environment["capture"] / "summary.json").read_text(encoding="utf-8")
    )
    assert len(receipt["images"]) == 13
    assert len(full_summary["thirdPartySigned"]) == 5
    assert all(len(line.encode()) < 3500 for line in result.stdout.splitlines())


@pytest.mark.parametrize("failure", ["generate", "sign"])
def test_invalid_release_signing_key_is_removed_after_failure(
    release_environment: dict[str, Any], failure: str
) -> None:
    release_environment["env"]["FAKE_FAIL_INVALID_SIGN"] = failure
    result = _run_build(release_environment)
    assert result.returncode != 0
    assert result.stdout.splitlines()[-1] == "build-release: invalid release artefact failed"
    key_directory = Path(release_environment["env"]["FAKE_CAPTURE_KEY"])
    key_info = json.loads(key_directory.read_text())
    assert key_info["mode"] == 0o700
    assert not Path(key_info["path"]).exists()
    assert not Path(key_info["path"]).parent.exists()


def test_failed_step_prints_its_last_lines_without_tokens(
    release_environment: dict[str, Any],
) -> None:
    token = ".".join(["eyJhbGciOiJSUzI1NiJ9", "eyJzdWIiOiJidWlsZCJ9", "c2lnbmF0dXJl"])
    release_environment["env"]["FAKE_FAIL_MESSAGE"] = (
        f"ERROR: failed to solve: exit code: 1 {token} {'A1b2' * 12}"
    )
    failed = _run_build(release_environment, fail_tool="trivy")
    assert failed.returncode != 0
    lines = failed.stdout.splitlines()
    assert lines[-1] == "build-release: scan and bill of materials failed"
    diagnostics = [line for line in lines if line.startswith("build-release: | ")]
    assert diagnostics
    assert any("ERROR: failed to solve: exit code: 1" in line for line in diagnostics)
    assert token not in failed.stdout
    assert "A1b2" * 12 not in failed.stdout
    assert all(len(line) <= 240 + len("build-release: | ") for line in diagnostics)


def test_read_summary_prints_only_site_or_cloud_image_fields(
    release_environment: dict[str, Any],
) -> None:
    built = _run_build(release_environment)
    assert built.returncode == 0, built.stderr + built.stdout
    summary_path = release_environment["capture"] / "summary.json"
    environment = release_environment["env"].copy()
    environment["FAKE_SUMMARY"] = str(summary_path)
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(  # noqa: S603
        [
            bash,  # noqa: S607
            str(ROOT / "scripts/build/read-summary.sh"),
            REGISTRY,
            VERSION,
            CLIENT_ID,
            "site",
            f"oci://{REGISTRY}/releases/platform",
            f"oci://{REGISTRY}/releases/local-zone",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    site = result.stdout.splitlines()
    assert site[:3] == [
        f"RELEASE_FIELD version={VERSION}",
        "CHECK tags=ok",
        "CHECK repositories=ok",
    ]
    assert "CHECK images=ok" not in site
    assert not any(
        line.startswith(("RELEASE_DIGEST image.", "RELEASE_FIELD image.")) for line in site
    )
    image_result = subprocess.run(  # noqa: S603
        [
            bash,  # noqa: S607
            str(ROOT / "scripts/build/read-summary.sh"),
            REGISTRY,
            VERSION,
            CLIENT_ID,
            "images",
            f"oci://{REGISTRY}/releases/platform",
            f"oci://{REGISTRY}/releases/local-zone",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=30,
    )
    assert image_result.returncode == 0, image_result.stderr
    images = image_result.stdout.splitlines()
    assert images[:3] == [
        f"RELEASE_FIELD version={VERSION}",
        "CHECK tags=ok",
        "CHECK repositories=ok",
    ]
    assert "CHECK images=ok" in images
    assert any(line.startswith("RELEASE_DIGEST image.") for line in images)
    assert any(line.startswith("RELEASE_FIELD image.") for line in images)
    assert len(result.stdout.encode()) < 3500
    assert len(image_result.stdout.encode()) < 3500
    login_calls = [
        call
        for call in _calls(release_environment)
        if call["tool"] == "oras" and call["args"][0] == "login"
    ]
    assert len(login_calls) >= 3
    assert all(
        call["docker_config_mode"] == 0o700
        and Path(call["docker_config"]).name == "docker"
        and Path(call["docker_config"]).parent.name.startswith(("release.", "summary."))
        and Path(call["docker_config"]).is_relative_to(release_environment["tool_dir"])
        for call in login_calls
    )


def test_read_summary_tag_markers_match_library_and_reject_old_tags(
    release_environment: dict[str, Any],
) -> None:
    built = _run_build(release_environment)
    assert built.returncode == 0, built.stderr + built.stdout
    summary_path = release_environment["capture"] / "summary.json"
    original = json.loads(summary_path.read_text(encoding="utf-8"))
    environment = release_environment["env"].copy() | {"FAKE_SUMMARY": str(summary_path)}
    bash = require_tool("bash")
    library = ROOT / "scripts/azure-ops.d/lib.sh"
    fields = {
        "platform": ("platformArtefact",),
        "release": ("releaseArtefact",),
        "invalid": ("invalidReleaseArtefact",),
        "admission-image": ("admissionProbeArtefacts", "image"),
        "admission-policy": ("admissionProbeArtefacts", "policy"),
    }

    def read(version: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [
                bash,
                str(ROOT / "scripts/build/read-summary.sh"),
                REGISTRY,
                version,
                CLIENT_ID,
                "site",
                f"oci://{REGISTRY}/releases/platform",
                f"oci://{REGISTRY}/releases/local-zone",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=30,
        )

    for version in (VERSION, "abcdef0-202612231037", "custom_release"):
        summary = json.loads(json.dumps(original))
        summary["version"] = version
        for field, path in fields.items():
            tag = subprocess.run(  # noqa: S603
                [
                    bash,
                    "-c",
                    'source "$1"; cp_release_artefact_tag "$2" "$3"',
                    "bash",
                    str(library),
                    version,
                    field,
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            artefact = summary
            for key in path:
                artefact = artefact[key]
            artefact["tag"] = tag
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        result = read(version)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[:3] == [
            f"RELEASE_FIELD version={version}",
            "CHECK tags=ok",
            "CHECK repositories=ok",
        ]
        for field, path in fields.items():
            artefact = summary
            for key in path:
                artefact = artefact[key]
            correct = artefact["tag"]
            artefact["tag"] = "old-tag"
            summary_path.write_text(json.dumps(summary), encoding="utf-8")
            result = read(version)
            assert result.returncode == 1
            assert result.stdout.splitlines() == [
                f"RELEASE_FIELD version={version}",
                "CHECK tags=mismatch",
            ]
            assert result.stderr == f"Release tag mismatch: {field}; run build-release again.\n"
            artefact["tag"] = correct

    summary["invalidReleaseArtefact"] = None
    summary["admissionProbeArtefacts"] = None
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    optional = read(version)
    assert optional.returncode == 0, optional.stderr
    assert optional.stdout.splitlines()[:3] == [
        f"RELEASE_FIELD version={version}",
        "CHECK tags=ok",
        "CHECK repositories=ok",
    ]


def test_read_summary_repository_and_image_markers(
    release_environment: dict[str, Any],
) -> None:
    built = _run_build(release_environment)
    assert built.returncode == 0, built.stderr + built.stdout
    summary_path = release_environment["capture"] / "summary.json"
    original = json.loads(summary_path.read_text(encoding="utf-8"))
    original["images"]["extra-service"] = f"{REGISTRY}/extra-service@sha256:" + "f" * 64
    environment = release_environment["env"].copy() | {"FAKE_SUMMARY": str(summary_path)}
    bash = require_tool("bash")
    platform = f"oci://{REGISTRY}/releases/platform"
    release = f"oci://{REGISTRY}/releases/local-zone"

    def read(
        summary: dict[str, Any], expected_release: str = release
    ) -> subprocess.CompletedProcess[str]:
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        return subprocess.run(  # noqa: S603
            [
                bash,
                str(ROOT / "scripts/build/read-summary.sh"),
                REGISTRY,
                VERSION,
                CLIENT_ID,
                "images",
                platform,
                expected_release,
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=30,
        )

    result = read(original)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:3] == [
        f"RELEASE_FIELD version={VERSION}",
        "CHECK tags=ok",
        "CHECK repositories=ok",
    ]
    assert "CHECK images=ok" in lines
    assert len(result.stdout.encode("utf-8")) < 4096
    openssl = require_tool("openssl")
    for name in ("platform", "release"):
        matching = [line for line in lines if line.startswith(f"PUBLIC_KEY_SPKI {name}=")]
        assert len(matching) == 1
        validated = subprocess.run(  # noqa: S603
            [openssl, "pkey", "-pubin", "-inform", "DER", "-noout"],
            input=base64.b64decode(matching[0].split("=", 1)[1], validate=True),
            capture_output=True,
            check=False,
        )
        assert validated.returncode == 0
    assert len(original["images"]) == 12
    for field in ("platform", "release", "invalid-release", "admission-image", "admission-policy"):
        assert len([line for line in lines if line.startswith(f"RELEASE_DIGEST {field}=")]) == 1
    for key, reference in original["images"].items():
        path, digest = reference.removeprefix(f"{REGISTRY}/").split("@")
        assert f"RELEASE_DIGEST image.{key}={digest}" in lines
        assert f"RELEASE_FIELD image.{key}.path={path}" in lines
    masked = subprocess.run(  # noqa: S603
        [bash, "-c", 'source "$1"; cp_mask_text', "bash", str(ROOT / "scripts/azure-ops.d/lib.sh")],
        input=result.stdout,
        capture_output=True,
        text=True,
        check=True,
    )
    assert masked.stdout == result.stdout

    mismatch = read(original, "oci://elsewhere/release")
    assert mismatch.returncode == 1
    assert mismatch.stdout.splitlines()[-1] == "CHECK repositories=mismatch"
    mismatch = read(original | {"platformRepository": "oci://elsewhere/platform"})
    assert mismatch.returncode == 1
    assert mismatch.stdout.splitlines()[-1] == "CHECK repositories=mismatch"
    invalid_key = read(original | {"platformPublicKey": "-----BEGIN PUBLIC KEY-----\ninvalid!!"})
    assert invalid_key.returncode == 1
    assert invalid_key.stderr == "Invalid release public key.\n"
    invalid_digest = json.loads(json.dumps(original))
    invalid_digest["admissionProbeArtefacts"]["image"]["digest"] = "sha256:invalid"
    mismatch = read(invalid_digest)
    assert mismatch.returncode == 1
    assert mismatch.stderr == "Invalid release artefact digest.\n"
    for images in (
        {},
        {"x" * 40: f"{REGISTRY}/valid@sha256:" + "a" * 64},
        {"x" * 39: f"{REGISTRY}/valid@sha256:" + "a" * 64},
        {"valid": f"{REGISTRY}/" + "x" * 40 + "@sha256:" + "a" * 64},
        {"valid": f"{REGISTRY}/" + "x" * 39 + "@sha256:" + "a" * 64},
        {"valid": f"{REGISTRY}/1.2.3.4@sha256:" + "a" * 64},
        {"eyJabcdefgh": f"{REGISTRY}/valid@sha256:" + "a" * 64},
        {"valid": "other.azurecr.io/valid@sha256:" + "a" * 64},
        {"valid": f"{REGISTRY}/valid@sha256:invalid"},
    ):
        changed = original | {"images": images}
        mismatch = read(changed)
        assert mismatch.returncode == 1
        assert mismatch.stdout.splitlines()[-1] == "CHECK images=mismatch"
        assert "RELEASE_DIGEST" not in mismatch.stdout


@pytest.mark.parametrize("df_fails", [False, True])
def test_read_summary_reports_failed_acr_login_and_removes_temporary_directory(
    tmp_path: Path, df_fails: bool
) -> None:
    tool_dir = tmp_path / "tools"
    fake_bin = tool_dir / "bin"
    fake_bin.mkdir(parents=True)
    log = tmp_path / "az.log"
    _write_executable(
        fake_bin / "az",
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$AZ_LOG"\n'
        'if [ "$1" = login ]; then exit 0; fi\n'
        'if [ "$1" = acr ] && [ "$2" = login ]; then exit 1; fi\n'
        "exit 2\n",
    )
    _write_executable(fake_bin / "getent", "#!/usr/bin/env bash\necho '10.0.0.1 STREAM registry'\n")
    _write_executable(fake_bin / "curl", "#!/usr/bin/env bash\nexit 0\n")
    if df_fails:
        _write_executable(fake_bin / "df", "#!/usr/bin/env bash\nexit 1\n")
    environment = os.environ | {"CP_BUILD_TOOLS_DIR": str(tool_dir), "AZ_LOG": str(log)}
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(  # noqa: S603
        [
            bash,
            str(ROOT / "scripts/build/read-summary.sh"),
            REGISTRY,
            VERSION,
            CLIENT_ID,
            "site",
            f"oci://{REGISTRY}/releases/platform",
            f"oci://{REGISTRY}/releases/local-zone",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=30,
    )
    assert result.returncode != 0
    free = "unknown" if df_fails else r"\d+"
    assert re.fullmatch(
        r"registry login server resolves: private\n"
        r"registry login server answers HTTPS: yes\n"
        rf"read-summary: line \d+ failed; free space {free} KiB\n",
        result.stderr,
    )
    assert [line.split()[:2] for line in log.read_text(encoding="utf-8").splitlines()] == [
        ["login", "--identity"],
        ["acr", "login"],
    ]
    assert not list(tool_dir.glob("summary.*"))


@pytest.fixture
def build_command_environment(tmp_path: Path) -> dict[str, str]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "git",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            if args[:1] == ["-C"]:
                args = args[2:]
            if args[:1] == ["ls-remote"] and os.environ.get("FAKE_GIT_LOG"):
                log = Path(os.environ["FAKE_GIT_LOG"])
                count = int(log.read_text()) + 1 if log.exists() else 1
                log.write_text(str(count))
                if count <= int(os.environ.get("FAKE_GIT_TRANSIENT", "0")):
                    print("connection reset by peer", file=sys.stderr)
                    raise SystemExit(1)
            if os.environ.get("FAKE_GIT_FAILURE") == " ".join(args):
                raise SystemExit(128)
            if args == ["rev-parse", "HEAD"]:
                print(os.environ["FAKE_SOURCE_COMMIT"])
            elif args == ["remote", "get-url", "origin"]:
                print(os.environ.get("FAKE_SOURCE_REPOSITORY",
                                     "git@example.org:team/project.git"))
            elif args == ["status", "--porcelain"]:
                print(os.environ.get("FAKE_SOURCE_CHANGES", ""), end="")
            elif args[:1] == ["ls-remote"]:
                print(os.environ.get("FAKE_REMOTE_COMMIT", os.environ["FAKE_SOURCE_COMMIT"])
                      + "\\trefs/heads/main")
            else:
                raise SystemExit(1)
            """
        ),
    )
    log = tmp_path / "az-calls.jsonl"
    az = fake_bin / "az"
    az.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            if args[:2] == ["account", "show"]:
                print(os.environ["AZURE_SUBSCRIPTION_ID"])
                raise SystemExit(0)
            with Path(os.environ["AZ_COMMAND_LOG"]).open("a", encoding="utf-8") as log:
                log.write(json.dumps(args) + "\\n")
            if args[:3] == ["stack", "group", "show"]:
                print(json.dumps({
                    "registryLoginServer": {"value": "crcp1234567890123456789.azurecr.io"},
                    "keyVaultName": {"value": "sample-vault"},
                    "releaseSigningKeyName": {"value": "release-signing"},
                    "platformSigningKeyName": {"value": "platform-signing"},
                    "buildIdentityClientId": {"value": "11111111-2222-3333-4444-555555555555"},
                    "buildMachineName": {"value": "vm-build"},
                }))
            elif args[:3] == ["vm", "get-instance-view", "--resource-group"]:
                states = json.loads(os.environ.get("AZ_MACHINE_STATES", "[]"))
                counter = Path(os.environ["AZ_COMMAND_LOG"] + ".states")
                index = int(counter.read_text()) if counter.exists() else 0
                counter.write_text(str(index + 1))
                state = states[min(index, len(states) - 1)] if states else (
                    os.environ.get("AZ_MACHINE_STATE", "PowerState/deallocated")
                )
                if state.startswith("ERROR:"):
                    print(state, file=sys.stderr)
                    raise SystemExit(1)
                print(state)
            elif args[:2] == ["vm", "start"]:
                pass
            elif args[:2] == ["vm", "stop"]:
                pass
            elif args[:2] == ["vm", "deallocate"]:
                pass
            elif args[:2] == ["acr", "show"]:
                print("/subscriptions/test/resourceGroups/rg-platform/providers/"
                      "Microsoft.ContainerRegistry/registries/private-registry")
            elif args[:3] == ["network", "private-endpoint-connection", "list"]:
                print("[]")
            elif args[:4] == ["network", "private-dns", "record-set", "a"]:
                pass
            elif args[:2] == ["resource", "list"]:
                command_log = Path(os.environ["AZ_COMMAND_LOG"])
                commands = []
                for resource in command_log.parent.glob(command_log.name + ".cp-*"):
                    if resource.name.endswith(".raw") or resource.name.endswith(".poll"):
                        continue
                    name = resource.name[len(command_log.name) + 1:]
                    commands.append({
                        "id": "/subscriptions/test/resourceGroups/rg-platform/"
                              "providers/Microsoft.Compute/virtualMachines/vm-build/"
                              "runCommands/" + name,
                        "name": name,
                    })
                print(json.dumps(commands))
            elif args[:2] == ["vm", "show"]:
                pass
            elif args[:3] == ["vm", "run-command", "show"]:
                name = args[args.index("--run-command-name") + 1]
                resource = Path(os.environ["AZ_COMMAND_LOG"] + "." + name)
                if not resource.exists():
                    print("ERROR: (ResourceNotFound) no run command", file=sys.stderr)
                    raise SystemExit(1)
                if name == os.environ.get("AZ_EXISTING_RUNNING_COMMAND"):
                    poll_count = Path(str(resource) + ".poll")
                    count = int(poll_count.read_text()) + 1 if poll_count.exists() else 1
                    poll_count.write_text(str(count))
                    if count >= 2:
                        response = json.loads(resource.read_text(encoding="utf-8"))
                        response["properties"]["instanceView"]["executionState"] = "Succeeded"
                        resource.write_text(json.dumps(response), encoding="utf-8")
                raw = Path(str(resource) + ".raw")
                if raw.exists():
                    print(raw.read_text(encoding="utf-8"), end="")
                else:
                    response = json.loads(resource.read_text(encoding="utf-8"))
                    properties = response.pop("properties")
                    print(json.dumps({**response, **properties}))
            elif args[:3] == ["vm", "run-command", "delete"]:
                name = args[args.index("--run-command-name") + 1]
                resource = Path(os.environ["AZ_COMMAND_LOG"] + "." + name)
                resource.unlink(missing_ok=True)
                Path(str(resource) + ".raw").unlink(missing_ok=True)
            elif args[:3] == ["vm", "run-command", "create"] and args[
                args.index("--run-command-name") + 1
            ].startswith("cp-release-summary-"):
                name = args[args.index("--run-command-name") + 1]
                calls = [
                    json.loads(line)
                    for line in Path(os.environ["AZ_COMMAND_LOG"]).read_text().splitlines()
                ]
                index = sum(
                    call[:3] == ["vm", "run-command", "create"]
                    and call[call.index("--run-command-name") + 1].startswith(
                        "cp-release-summary-"
                    )
                    for call in calls
                ) - 1
                responses = json.loads(os.environ["AZ_RELEASE_RESPONSES"])
                response = responses[min(index, len(responses) - 1)]
                if "create_error" in response:
                    print(response["create_error"], file=sys.stderr)
                    raise SystemExit(1)
                if "local_exit" in response:
                    raise SystemExit(response["local_exit"])
                if "show_output" in response:
                    resource = Path(os.environ["AZ_COMMAND_LOG"] + "." + name)
                    resource.write_text("{}", encoding="utf-8")
                    Path(str(resource) + ".raw").write_text(
                        response["show_output"], encoding="utf-8"
                    )
                    raise SystemExit(0)
                try:
                    old_response = json.loads(response.get("output", ""))
                    message = old_response["value"][0]["message"]
                    output = message.split("[stdout]\\n", 1)[1].split("\\n[stderr]\\n", 1)[0]
                    error = message.split("[stderr]\\n", 1)[1]
                except (IndexError, KeyError, TypeError, json.JSONDecodeError):
                    output = response.get("output", "")
                    error = response.get("error", "")
                exit_code = response.get("exit", 0)
                resource = {
                    "tags": {
                        "cp-script-hash": args[args.index("--tags") + 1].split("=", 1)[1]
                    },
                    "properties": {
                        "provisioningState": "Succeeded",
                        "instanceView": {
                            "executionState": "Succeeded" if exit_code == 0 else "Failed",
                            "exitCode": exit_code,
                            "output": output,
                            "error": error,
                        },
                    },
                }
                Path(os.environ["AZ_COMMAND_LOG"] + "." + name).write_text(
                    json.dumps(resource), encoding="utf-8"
                )
            elif args[:3] == ["vm", "run-command", "create"]:
                name = args[args.index("--run-command-name") + 1]
                if name == "cp-build-tools":
                    stdout = "build-tools: ready"
                else:
                    image_count = int(os.environ.get("AZ_RECEIPT_IMAGE_COUNT", "1"))
                    image_digests = {
                        ("workflow-host" if index == 1 else f"sample-image-{index:02d}"):
                        "sha256:" + "a" * 64
                        for index in range(1, image_count + 1)
                    }
                    summary = {
                        "version": os.environ.get("AZ_RECEIPT_VERSION", "0123456-42"),
                        "commit": os.environ.get(
                            "AZ_RECEIPT_COMMIT",
                            "0123456789abcdef0123456789abcdef01234567",
                        ),
                        "images": dict.fromkeys(image_digests),
                        "scan": {name: [0, 1, 2, 3, 4] for name in image_digests},
                        "platformArtefact": os.environ.get(
                            "AZ_RECEIPT_PLATFORM_DIGEST", "sha256:" + "b" * 64
                        ),
                        "releaseArtefact": "sha256:" + "c" * 64,
                        "invalidReleaseArtefact": os.environ.get(
                            "AZ_RECEIPT_INVALID_RELEASE_DIGEST", "sha256:" + "d" * 64
                        ),
                        "admissionProbeArtefacts": {
                            "image": {
                                "tag": os.environ.get("AZ_RECEIPT_VERSION", "0123456-42")
                                + "-admission-image",
                                "digest": "sha256:" + "e" * 64,
                            },
                            "policy": {
                                "tag": os.environ.get("AZ_RECEIPT_VERSION", "0123456-42")
                                + "-admission-policy",
                                "digest": "sha256:" + "f" * 64,
                            },
                        },
                    }
                    if os.environ.get("AZ_BUILD_STEP_FAILURE"):
                        step = os.environ["AZ_BUILD_STEP_FAILURE"]
                        stdout = (
                            "build-release: " + step + "\\n"
                            "build-release: | failed step diagnostic\\n"
                            "build-release: " + step + " failed"
                        )
                    else:
                        stdout = "build-release: source\\nbuild-release: summary\\n" + json.dumps(
                            summary, separators=(",", ":")
                        )
                        markers = [
                            "BUILD_DIGEST images/" + key + "=" + value
                            for key, value in image_digests.items()
                        ] + [
                            "BUILD_DIGEST platform=" + summary["platformArtefact"],
                            "BUILD_DIGEST release=" + summary["releaseArtefact"],
                            "BUILD_DIGEST invalid-release=" + summary["invalidReleaseArtefact"],
                            "BUILD_DIGEST admission-image="
                            + summary["admissionProbeArtefacts"]["image"]["digest"],
                            "BUILD_DIGEST admission-policy="
                            + summary["admissionProbeArtefacts"]["policy"]["digest"],
                        ]
                        mode = os.environ.get("AZ_RECEIPT_MARKER_MODE")
                        if mode == "missing":
                            markers = []
                        elif mode == "malformed":
                            markers[0] = "BUILD_DIGEST images/workflow-host=sha256:invalid"
                        if mode != "missing-commit":
                            markers.append("BUILD_COMMIT " + summary["commit"][:12])
                        stdout += "\\n" + "\\n".join(markers)
                response = {
                    "tags": {
                        "cp-script-hash": args[args.index("--tags") + 1].split("=", 1)[1]
                    },
                    "properties": {
                        "provisioningState": "Succeeded",
                        "instanceView": {
                            "executionState": "Succeeded",
                            "exitCode": 0,
                            "output": stdout,
                            "error": "",
                        },
                    }
                }
                Path(os.environ["AZ_COMMAND_LOG"] + "." + name).write_text(
                    json.dumps(response), encoding="utf-8"
                )
            else:
                raise SystemExit("unexpected fake az call: " + " ".join(args))
            """
        ),
        encoding="utf-8",
    )
    _write_executable(az, az.read_text(encoding="utf-8"))
    return {key: value for key, value in os.environ.items() if not key.startswith("GITHUB_")} | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "AZ_COMMAND_LOG": str(log),
        "AZURE_SUBSCRIPTION_ID": "test",
        "AZURE_RESOURCE_GROUP": "rg-platform",
        "AZURE_LOCATION": "swedencentral",
        "CP_BUILD_MACHINE_LEASE_DIR": str(tmp_path / "build-machine-leases"),
        "CP_LOG_DIR": str(tmp_path / "logs"),
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
        "FAKE_SOURCE_COMMIT": COMMIT,
        "CP_RELEASE_NUMBER": VERSION,
    }


def _run_build_command(environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(OPS)],  # noqa: S607
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


@pytest.fixture
def release_read_environment(build_command_environment: dict[str, str]) -> dict[str, str]:
    environment = build_command_environment
    fake_bin = Path(environment["PATH"].split(os.pathsep)[0])
    _write_executable(
        fake_bin / "sleep",
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "with Path(os.environ['SLEEP_LOG']).open('a', encoding='utf-8') as log:\n"
        "    log.write(' '.join(sys.argv[1:]) + '\\n')\n",
    )
    environment.update(
        {
            "SLEEP_LOG": str(fake_bin / "sleep.log"),
            "CP_RELEASE_READ_PAUSE": "0",
            "CP_RELEASE_READ_ATTEMPTS": "3",
        }
    )
    return environment


def _run_release_read(
    environment: dict[str, str],
    responses: list[dict[str, Any]],
    deadline: int = 120,
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    environment["AZ_RELEASE_RESPONSES"] = json.dumps(responses)
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(  # noqa: S603
        [
            bash,
            "-c",
            "source scripts/azure-ops.d/lib.sh; CP_DEADLINE=$((SECONDS + $1)); "
            'cp_release_read "$2" site',
            "release-read",
            str(deadline),
            VERSION,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    return result, calls


def _release_response(message: str, code: str = "ProvisioningState/succeeded") -> str:
    return json.dumps({"value": [{"code": code, "message": message}]})


def test_release_fake_returns_raw_show_output(release_read_environment: dict[str, str]) -> None:
    environment = release_read_environment
    environment["AZ_RELEASE_RESPONSES"] = json.dumps([{"show_output": "raw\nvalue"}])
    az = str(Path(environment["PATH"].split(os.pathsep)[0]) / "az")
    command = [az, "vm", "run-command"]
    subprocess.run(  # noqa: S603
        [*command, "create", "--run-command-name", "cp-release-summary-site"],
        env=environment,
        capture_output=True,
        check=True,
    )
    result = subprocess.run(  # noqa: S603
        [*command, "show", "--run-command-name", "cp-release-summary-site"],
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "raw\nvalue"


def _count_calls(calls: list[list[str]], prefix: list[str]) -> int:
    return sum(call[: len(prefix)] == prefix for call in calls)


def _parse_release_markers(markers: str, kind: str = "site") -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [
            require_tool("bash"),
            "-c",
            'source "$1"; cp_release_parse_markers "$2"',
            "parse",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
            kind,
        ],
        input=markers,
        capture_output=True,
        check=False,
        text=True,
    )


def _site_marker_lines() -> list[str]:
    key = "".join(PUBLIC_KEY.splitlines()[1:-1])
    digest = "sha256:" + "a" * 64
    return [
        f"RELEASE_FIELD version={VERSION}",
        "CHECK tags=ok",
        "CHECK repositories=ok",
        f"PUBLIC_KEY_SPKI platform={key}",
        f"PUBLIC_KEY_SPKI release={key}",
        f"RELEASE_DIGEST platform={digest}",
        f"RELEASE_DIGEST release={digest}",
    ]


@pytest.mark.parametrize("kind", ["site", "images"])
def test_release_marker_parser_accepts_complete_output(kind: str) -> None:
    lines = _site_marker_lines()
    digest = "sha256:" + "a" * 64
    lines += [
        f"RELEASE_DIGEST invalid-release={digest}",
        f"RELEASE_DIGEST admission-image={digest}",
        f"RELEASE_DIGEST admission-policy={digest}",
    ]
    if kind == "images":
        lines.append("CHECK images=ok")
    for index in range(12):
        if kind == "images":
            lines += [
                f"RELEASE_FIELD image.unit-{index}.path=unit-{index}",
                f"RELEASE_DIGEST image.unit-{index}={digest}",
            ]
    result = _parse_release_markers("\n".join(lines) + "\n", kind)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout.splitlines() == [line.replace(" ", ".", 1) for line in lines]


@pytest.mark.parametrize(
    ("markers", "error"),
    [
        ("UNKNOWN secret-value\n", "unexpected line type"),
        ("RELEASE_FIELD version=v1\nRELEASE_FIELD version=v1\n", "duplicate RELEASE_FIELD version"),
        ("CHECK tags=mismatch\n", "mismatch CHECK tags"),
        ("RELEASE_DIGEST platform=sha256:abc\n", "malformed RELEASE_DIGEST platform"),
        ("RELEASE_FIELD version=1.2.3.4\n", "malformed RELEASE_FIELD version"),
        ("PUBLIC_KEY_SPKI other=" + "a" * 100 + "\n", "unexpected PUBLIC_KEY_SPKI other"),
    ],
)
def test_release_marker_parser_refuses_invalid_output(markers: str, error: str) -> None:
    result = _parse_release_markers(markers)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"Invalid release markers: {error}.\n"


@pytest.mark.parametrize("kind", ["RELEASE_FIELD", "RELEASE_DIGEST", "PUBLIC_KEY_SPKI", "CHECK"])
def test_release_marker_parser_rejects_unknown_key(kind: str) -> None:
    result = _parse_release_markers(f"{kind} other=secret-value\n")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"Invalid release markers: unexpected {kind} other.\n"


@pytest.mark.parametrize(
    "missing",
    [
        "RELEASE_FIELD version",
        "CHECK tags",
        "CHECK repositories",
        "RELEASE_DIGEST platform",
        "RELEASE_DIGEST release",
        "PUBLIC_KEY_SPKI platform",
        "PUBLIC_KEY_SPKI release",
        "CHECK images",
    ],
)
def test_release_marker_parser_requires_each_marker(missing: str) -> None:
    lines = _site_marker_lines() + [
        "CHECK images=ok",
        "RELEASE_FIELD image.unit.path=unit",
        "RELEASE_DIGEST image.unit=sha256:" + "a" * 64,
    ]
    lines = [line for line in lines if not line.startswith(missing + "=")]
    result = _parse_release_markers("\n".join(lines) + "\n", "images")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"Invalid release markers: missing {missing}.\n"


@pytest.mark.parametrize(
    ("extra", "kind", "error"),
    [
        ("", "images", "missing CHECK images"),
        ("CHECK images=ok\n", "images", "missing RELEASE_DIGEST image"),
        (
            "CHECK images=ok\nRELEASE_DIGEST image.unit=sha256:" + "a" * 64 + "\n",
            "images",
            "missing RELEASE_FIELD image.unit.path",
        ),
        (
            "CHECK images=ok\nRELEASE_FIELD image.unit.path=unit\n",
            "images",
            "missing RELEASE_DIGEST image.unit",
        ),
        (
            "RELEASE_FIELD image.unit.path=unit\n",
            "site",
            "unexpected RELEASE_FIELD image.unit.path",
        ),
        (
            "RELEASE_DIGEST image.unit=sha256:" + "a" * 64 + "\n",
            "site",
            "unexpected RELEASE_DIGEST image.unit",
        ),
        ("CHECK images=ok\n", "site", "unexpected CHECK images"),
    ],
)
def test_release_marker_parser_enforces_image_pairs(extra: str, kind: str, error: str) -> None:
    result = _parse_release_markers("\n".join(_site_marker_lines()) + "\n" + extra, kind)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"Invalid release markers: {error}.\n"


def test_release_marker_parser_rejects_unknown_kind() -> None:
    result = _parse_release_markers("\n".join(_site_marker_lines()), "unknown")
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == "Invalid release marker kind.\n"


@pytest.mark.parametrize("kind", ["site", "images"])
def test_release_summary_from_markers_matches_build_receipt(
    release_environment: dict[str, Any], kind: str
) -> None:
    built = _run_build(release_environment)
    assert built.returncode == 0, built.stderr + built.stdout
    environment = release_environment["env"].copy()
    environment["FAKE_SUMMARY"] = str(release_environment["capture"] / "summary.json")
    platform = f"oci://{REGISTRY}/releases/platform"
    release = f"oci://{REGISTRY}/releases/local-zone"
    command = [
        require_tool("bash"),
        str(ROOT / "scripts/build/read-summary.sh"),
        REGISTRY,
        VERSION,
        CLIENT_ID,
        kind,
        platform,
        release,
    ]
    markers = subprocess.run(  # noqa: S603
        command,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    parsed = _parse_release_markers(markers.stdout, kind)
    assert parsed.returncode == 0, parsed.stderr
    rebuilt = subprocess.run(  # noqa: S603
        [
            require_tool("bash"),
            "-c",
            'source "$1"; cp_release_summary_from_markers "$2" "$3" "$4" "$5"',
            "summary",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
            kind,
            REGISTRY,
            platform,
            release,
        ],
        input=parsed.stdout,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert rebuilt.returncode == 0, rebuilt.stderr
    source_summary = json.loads(Path(environment["FAKE_SUMMARY"]).read_text(encoding="utf-8"))
    expected = (
        {
            key: source_summary[key]
            for key in (
                "version",
                "platformRepository",
                "releaseRepository",
                "platformArtefact",
                "releaseArtefact",
                "invalidReleaseArtefact",
                "admissionProbeArtefacts",
                "platformPublicKey",
                "releasePublicKey",
            )
        }
        if kind == "site"
        else {"version": source_summary["version"], "images": source_summary["images"]}
    )
    assert json.loads(rebuilt.stdout) == expected


@pytest.mark.parametrize("names", [(), ("image",), ("policy",), ("image", "policy")])
def test_release_summary_from_markers_optional_admission(names: tuple[str, ...]) -> None:
    digest = "sha256:" + "a" * 64
    lines = _site_marker_lines()
    lines.extend(f"RELEASE_DIGEST admission-{name}={digest}" for name in names)
    parsed = _parse_release_markers("\n".join(lines) + "\n")
    assert parsed.returncode == 0, parsed.stderr
    result = subprocess.run(  # noqa: S603
        [
            require_tool("bash"),
            "-c",
            'source "$1"; cp_release_summary_from_markers site "$2" platform release',
            "summary",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
            REGISTRY,
        ],
        input=parsed.stdout,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    admission = json.loads(result.stdout)["admissionProbeArtefacts"]
    expected = {name: {"tag": f"{VERSION}-admission-{name}", "digest": digest} for name in names}
    assert admission == (expected or None)


def _release_public_key_pem(name: str, value: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [
            require_tool("bash"),
            "-c",
            'source "$1"; cp_release_public_key_pem "$2"',
            "public-key",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
            name,
        ],
        input=value + "\n",
        capture_output=True,
        check=False,
        text=True,
    )


def test_release_public_key_pem_accepts_p256_and_logs_fingerprint() -> None:
    value = "".join(PUBLIC_KEY.splitlines()[1:-1])
    result = _release_public_key_pem("platform", value)
    assert result.returncode == 0
    assert result.stdout == PUBLIC_KEY
    assert (
        result.stderr == f"platform sha256:{hashlib.sha256(base64.b64decode(value)).hexdigest()}\n"
    )
    assert value not in result.stderr


@pytest.mark.parametrize("kind", ["truncated", "random", "invalid-base64", "wrong-curve"])
def test_release_public_key_pem_refuses_invalid_keys(kind: str) -> None:
    value = "".join(PUBLIC_KEY.splitlines()[1:-1])
    if kind == "truncated":
        value = base64.b64encode(base64.b64decode(value)[:-4]).decode()
    elif kind == "random":
        value = base64.b64encode(b"not a public key" * 6).decode()
    elif kind == "invalid-base64":
        value = value[:-1] + "!"
    else:
        key = subprocess.run(  # noqa: S603
            [
                require_tool("openssl"),
                "genpkey",
                "-algorithm",
                "EC",
                "-pkeyopt",
                "ec_paramgen_curve:secp384r1",
            ],
            capture_output=True,
            check=True,
        ).stdout
        der = subprocess.run(  # noqa: S603
            [require_tool("openssl"), "pkey", "-pubout", "-outform", "DER"],
            input=key,
            capture_output=True,
            check=True,
        ).stdout
        value = base64.b64encode(der).decode()
    result = _release_public_key_pem("release", value)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "Invalid release public key: release.\n"
    assert value not in result.stderr


def test_release_read_retries_invalid_then_prints_summary_and_cleans_up(
    release_read_environment: dict[str, str],
) -> None:
    markers = "\n".join(_site_marker_lines())
    result, calls = _run_release_read(
        release_read_environment,
        [
            {"output": _release_response("[stdout]\nunknown\nextra\n[stderr]\n")},
            {"output": _release_response(f"[stdout]\n{markers}\n\n[stderr]\n")},
        ],
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "version": VERSION,
        "platformRepository": f"oci://{REGISTRY}/releases/platform",
        "releaseRepository": f"oci://{REGISTRY}/releases/local-zone",
        "platformArtefact": {"tag": VERSION, "digest": "sha256:" + "a" * 64},
        "releaseArtefact": {"tag": VERSION, "digest": "sha256:" + "a" * 64},
        "invalidReleaseArtefact": None,
        "admissionProbeArtefacts": None,
        "platformPublicKey": PUBLIC_KEY,
        "releasePublicKey": PUBLIC_KEY,
    }
    assert result.stderr == ""
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 2
    assert _count_calls(calls, ["vm", "start"]) == 1
    assert _count_calls(calls, ["vm", "deallocate"]) == 1


@pytest.mark.parametrize(
    ("states", "start_count", "cleanup"),
    [
        (["starting", "running"], 0, None),
        (["stopping", "stopped"], 1, "stop"),
        (["deallocating", "deallocated"], 1, "deallocate"),
        (["stopped"], 1, "stop"),
    ],
)
def test_release_read_waits_for_build_machine_power_transition(
    release_read_environment: dict[str, str],
    states: list[str],
    start_count: int,
    cleanup: str | None,
) -> None:
    release_read_environment["AZ_MACHINE_STATES"] = json.dumps(
        [f"PowerState/{state}" for state in states]
    )
    markers = "\n".join(_site_marker_lines())
    result, calls = _run_release_read(
        release_read_environment,
        [{"output": _release_response(f"[stdout]\n{markers}\n\n[stderr]\n")}],
    )
    assert result.returncode == 0, result.stderr
    assert _count_calls(calls, ["vm", "get-instance-view"]) == len(states)
    assert _count_calls(calls, ["vm", "start"]) == start_count
    assert _count_calls(calls, ["vm", "stop"]) == (cleanup == "stop")
    assert _count_calls(calls, ["vm", "deallocate"]) == (cleanup == "deallocate")


@pytest.mark.parametrize("state", ["PowerState/unknown", "untrusted-state-value", ""])
def test_release_read_reports_unknown_build_machine_state(
    release_read_environment: dict[str, str], state: str
) -> None:
    release_read_environment["AZ_MACHINE_STATES"] = json.dumps([state])
    result, calls = _run_release_read(release_read_environment, [])
    assert result.returncode != 0
    assert result.stderr == "Build machine state is unavailable.\n"
    assert _count_calls(calls, ["vm", "get-instance-view"]) == 1
    assert _count_calls(calls, ["vm", "start"]) == 0


@pytest.mark.parametrize(
    "error", ["ERROR: (ResourceNotFound) private-value", "ERROR: (Forbidden) private-value"]
)
def test_release_read_does_not_retry_permanent_power_read_failure(
    release_read_environment: dict[str, str], error: str
) -> None:
    release_read_environment["AZ_MACHINE_STATES"] = json.dumps([error])
    result, calls = _run_release_read(release_read_environment, [])
    assert result.returncode != 0
    assert _count_calls(calls, ["vm", "get-instance-view"]) == 1
    assert _count_calls(calls, ["vm", "start"]) == 0
    assert "private-value" not in result.stdout + result.stderr


def test_release_read_retries_transient_power_read(
    release_read_environment: dict[str, str],
) -> None:
    release_read_environment["AZ_MACHINE_STATES"] = json.dumps(
        ["ERROR: (ServiceUnavailable) private-value", "PowerState/running"]
    )
    markers = "\n".join(_site_marker_lines())
    result, calls = _run_release_read(
        release_read_environment,
        [{"output": _release_response(f"[stdout]\n{markers}\n\n[stderr]\n")}],
    )
    assert result.returncode == 0
    assert _count_calls(calls, ["vm", "get-instance-view"]) == 2
    assert "private-value" not in result.stdout + result.stderr


def test_release_read_reports_final_invalid_response_shape_and_errors(
    release_read_environment: dict[str, str],
) -> None:
    marker = "untrusted-output-marker"
    response = _release_response(
        f"Enable succeeded: \n[stdout]\n{marker}\nsecond\n\n[stderr]\nfirst\nthird\n"
    )
    result, calls = _run_release_read(release_read_environment, [{"output": response}])
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        "The build machine returned an invalid release summary.",
        "Run command status: ProvisioningState/succeeded; output lines: 2; error output lines: 2.",
        "Build machine error: first",
        "Build machine error: third",
        "Release summary read attempts: 3.",
    ]
    assert marker not in result.stdout + result.stderr
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 3
    assert _count_calls(calls, ["vm", "start"]) == 1
    assert _count_calls(calls, ["vm", "deallocate"]) == 1


def test_release_read_masks_and_limits_final_error_lines(
    release_read_environment: dict[str, str],
) -> None:
    token = "ey" + "J" + "a" * 10 + ".payload.signature"
    long_value = "A1b2" * 12
    identifier = CLIENT_ID
    registry_name = REGISTRY.split(".")[0]
    marker = "untrusted-output-marker"
    errors = [
        "omitted first line",
        "omitted second line",
        f"token {token}",
        f"value {long_value}",
        f"identifier {identifier}",
        f"registry {registry_name}",
        "x " * 150,
    ]
    response = _release_response(f"[stdout]\n{marker}\n[stderr]\n" + "\n\n".join(errors) + "\n")
    result, calls = _run_release_read(release_read_environment, [{"output": response}])
    assert result.returncode != 0
    assert result.stdout == ""
    assert marker not in result.stderr
    diagnostic_lines = [
        line for line in result.stderr.splitlines() if line.startswith("Build machine error: ")
    ]
    assert diagnostic_lines == [
        "Build machine error: token <token>",
        "Build machine error: value <redacted>",
        "Build machine error: identifier <id>",
        "Build machine error: registry <registry>",
        "Build machine error: " + ("x " * 120),
    ]
    assert all(len(line) <= 240 + len("Build machine error: ") for line in diagnostic_lines)
    assert all(
        value not in result.stderr for value in (token, long_value, identifier, registry_name)
    )
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 3


@pytest.mark.parametrize("marker", ["untrusted-output-marker", "untrusted[stderr]marker"])
def test_release_read_without_stderr_prints_no_error_lines(
    release_read_environment: dict[str, str], marker: str
) -> None:
    release_read_environment["CP_RELEASE_READ_ATTEMPTS"] = "1"
    result, calls = _run_release_read(
        release_read_environment, [{"output": _release_response(f"[stdout]\n{marker}\n")}]
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.splitlines()[0] == "The build machine returned an invalid release summary."
    assert len(result.stderr.splitlines()) == 2
    assert result.stderr.splitlines()[1].startswith("Run command status: ")
    assert marker not in result.stderr
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 1


def test_release_read_masks_value_crossing_line_limit(
    release_read_environment: dict[str, str],
) -> None:
    release_read_environment["CP_RELEASE_READ_ATTEMPTS"] = "1"
    value = "A1b2" * 12
    response = _release_response("[stdout]\n\n[stderr]\n" + "x " * 115 + value + "\n")
    result, _ = _run_release_read(release_read_environment, [{"output": response}])
    assert result.returncode != 0
    assert result.stderr.splitlines()[-1] == "Build machine error: " + "x " * 115 + "<redacted>"
    assert value[:10] not in result.stderr


def test_release_read_reports_failed_run_command_without_shape(
    release_read_environment: dict[str, str],
) -> None:
    marker = "untrusted-error-marker"
    result, calls = _run_release_read(
        release_read_environment, [{"output": marker, "error": marker, "exit": 1}]
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        "The release summary could not be read on the build machine.",
        "Release summary read attempts: 3.",
    ]
    assert marker not in result.stdout + result.stderr
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 3


def test_release_read_reports_masked_create_failure(
    release_read_environment: dict[str, str],
) -> None:
    release_read_environment["CP_RELEASE_READ_ATTEMPTS"] = "1"
    result, calls = _run_release_read(
        release_read_environment,
        [{"create_error": f"ERROR: (AuthorizationFailed) identity {CLIENT_ID} denied"}],
    )
    assert result.returncode == 1
    assert result.stderr.splitlines() == [
        "Run Command cp-release-summary-site failed (code AuthorizationFailed).",
        "ERROR: (AuthorizationFailed) identity <id> denied",
        "The release summary could not be read on the build machine.",
    ]
    assert CLIENT_ID not in result.stdout + result.stderr
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 1


@pytest.mark.parametrize("exit_status", [137, 143])
def test_release_read_does_not_retry_signal_terminated_command(
    release_read_environment: dict[str, str], exit_status: int
) -> None:
    result, calls = _run_release_read(release_read_environment, [{"local_exit": exit_status}])
    assert result.returncode != 0
    assert result.returncode == exit_status
    assert result.stderr.splitlines() == [
        "The release summary could not be read on the build machine."
    ]
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 1
    assert _count_calls(calls, ["vm", "deallocate"]) == 1
    assert not Path(release_read_environment["SLEEP_LOG"]).exists()


def test_release_read_does_not_retry_interrupted_wait(
    release_read_environment: dict[str, str],
) -> None:
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(  # noqa: S603
        [
            bash,
            "-c",
            "source scripts/azure-ops.d/lib.sh; "
            'cp_vm_run_command() { echo called >>"$SLEEP_LOG"; return 75; }; '
            'cp_release_read "$1" site',
            "release-read",
            VERSION,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=release_read_environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 75
    assert Path(release_read_environment["SLEEP_LOG"]).read_text(encoding="utf-8") == "called\n"
    calls = [
        json.loads(line)
        for line in Path(release_read_environment["AZ_COMMAND_LOG"])
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert _count_calls(calls, ["vm", "deallocate"]) == 1


def test_release_read_reports_attempts_on_helper_incomplete(
    release_read_environment: dict[str, str],
) -> None:
    result = subprocess.run(  # noqa: S603
        [
            require_tool("bash"),
            "-c",
            "source scripts/azure-ops.d/lib.sh; "
            'cp_vm_run_command() { echo called >>"$SLEEP_LOG"; '
            '[ "$(wc -l <"$SLEEP_LOG")" -ne 2 ] || return 75; return 1; }; '
            'cp_release_read "$1" site',
            "release-read",
            VERSION,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=release_read_environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 75
    assert result.stderr.splitlines() == [
        "The release summary could not be read on the build machine.",
        "Release summary read attempts: 2.",
    ]
    assert Path(release_read_environment["SLEEP_LOG"]).read_text(encoding="utf-8").splitlines() == [
        "called",
        "called",
    ]


def test_release_read_reports_attempts_when_later_read_is_interrupted(
    release_read_environment: dict[str, str],
) -> None:
    result, calls = _run_release_read(release_read_environment, [{"exit": 1}, {"local_exit": 143}])
    assert result.returncode == 143
    assert result.stderr.splitlines() == [
        "The release summary could not be read on the build machine.",
        "Release summary read attempts: 2.",
    ]
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 2
    assert _count_calls(calls, ["vm", "deallocate"]) == 1


def test_release_read_stops_before_pause_exceeds_deadline(
    release_read_environment: dict[str, str],
) -> None:
    release_read_environment["CP_RELEASE_READ_PAUSE"] = "30"
    result, calls = _run_release_read(
        release_read_environment, [{"output": _release_response("[stdout]\n\n[stderr]\n")}], 10
    )
    assert result.returncode != 0
    assert result.stderr.splitlines() == [
        "The build machine returned an invalid release summary.",
        "Run command status: ProvisioningState/succeeded; output lines: 0; error output lines: 0.",
    ]
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 1
    assert not Path(release_read_environment["SLEEP_LOG"]).exists()
    assert _count_calls(calls, ["vm", "deallocate"]) == 1


@pytest.mark.parametrize(
    ("attempts", "pause"),
    [("0", "-1"), ("invalid", "invalid")],
)
def test_release_read_invalid_settings_fall_back_to_defaults(
    release_read_environment: dict[str, str], attempts: str, pause: str
) -> None:
    release_read_environment["CP_RELEASE_READ_ATTEMPTS"] = attempts
    release_read_environment["CP_RELEASE_READ_PAUSE"] = pause
    result, calls = _run_release_read(
        release_read_environment, [{"output": _release_response("[stdout]\n\n[stderr]\n")}]
    )
    assert result.returncode != 0
    assert result.stderr.endswith("Release summary read attempts: 3.\n")
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 3
    assert (
        Path(release_read_environment["SLEEP_LOG"]).read_text(encoding="utf-8").splitlines()
        == ["5"] * 12
    )


@pytest.mark.parametrize(
    ("response", "shape"),
    [
        ("not JSON", "The run command response is not JSON."),
        ('{"value":[]}', "The run command response holds no status."),
        ('{"value":{}}', "The run command response holds no status."),
    ],
)
def test_release_read_reports_non_json_or_missing_status_shape(
    release_read_environment: dict[str, str], response: str, shape: str
) -> None:
    release_read_environment["CP_RELEASE_READ_ATTEMPTS"] = "1"
    result, calls = _run_release_read(release_read_environment, [{"show_output": response}])
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        "The build machine returned an invalid release summary.",
        shape,
    ]
    assert _count_calls(calls, ["vm", "run-command", "create"]) == 1


@pytest.mark.parametrize(
    ("configured", "expected"), [("release_1", "release_1"), (None, "0123456-202612231234")]
)
def test_build_release_command_version_sources(
    build_command_environment: dict[str, str], configured: str | None, expected: str
) -> None:
    environment = build_command_environment
    fake_bin = Path(environment["PATH"].split(os.pathsep)[0])
    real_date = require_tool("date")
    _write_executable(
        fake_bin / "date",
        f'#!/bin/sh\nif [ "$1" = -u ]; then echo 202612231234; else exec "{real_date}" "$@"; fi\n',
    )
    if configured is None:
        environment.pop("CP_RELEASE_NUMBER")
    else:
        environment["CP_RELEASE_NUMBER"] = configured
    environment["AZ_RECEIPT_VERSION"] = expected
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Version: {expected}" in result.stdout
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert any(f"arg3={expected}" in call for call in calls)


@pytest.mark.parametrize("version", ["", ".bad", "-bad", "bad+value", "1.2.3.4", "a" * 40])
def test_build_release_command_rejects_invalid_version_before_azure(
    build_command_environment: dict[str, str], version: str
) -> None:
    build_command_environment["CP_RELEASE_NUMBER"] = version
    result = _run_build_command(build_command_environment)
    assert result.returncode == 3, result.stdout + result.stderr
    assert "Invalid release version." in result.stdout + result.stderr
    assert not Path(build_command_environment["AZ_COMMAND_LOG"]).exists()


@pytest.mark.parametrize(
    ("setting", "value", "message"),
    [
        ("FAKE_SOURCE_CHANGES", " M tracked.txt\n", "Source tree is not clean."),
        ("FAKE_REMOTE_COMMIT", "a" * 40, "Source commit is not available on the remote."),
        ("CP_SOURCE_REPOSITORY", "file:///tmp/source", "Invalid source repository."),
        ("CP_SOURCE_REPOSITORY", "team/project", "Invalid source repository."),
        ("CP_SOURCE_COMMIT", "not-a-commit", "Invalid source commit."),
    ],
)
def test_build_release_source_preflight(
    build_command_environment: dict[str, str], setting: str, value: str, message: str
) -> None:
    build_command_environment[setting] = value
    result = _run_build_command(build_command_environment)
    assert result.returncode == 3, result.stdout + result.stderr
    assert message in result.stdout + result.stderr
    assert not Path(build_command_environment["AZ_COMMAND_LOG"]).exists()


def test_build_release_uses_explicit_source(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    commit = "b" * 40
    environment["CP_SOURCE_COMMIT"] = commit
    environment["FAKE_REMOTE_COMMIT"] = commit
    environment["AZ_RECEIPT_COMMIT"] = commit
    environment["CP_SOURCE_REPOSITORY"] = "https://example.org/team/project"
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert any("arg1=https://example.org/team/project.git" in call for call in calls)
    assert any(f"arg2={commit}" in call for call in calls)


def test_build_release_explicit_source_without_local_head(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    environment["CP_SOURCE_COMMIT"] = COMMIT
    environment["FAKE_GIT_FAILURE"] = "rev-parse HEAD"
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Version: {VERSION}" in result.stdout


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("rev-parse HEAD", "Invalid source commit."),
        ("remote get-url origin", "Invalid source repository."),
    ],
)
def test_build_release_git_lookup_failure_is_preflight(
    build_command_environment: dict[str, str], failure: str, message: str
) -> None:
    build_command_environment["FAKE_GIT_FAILURE"] = failure
    result = _run_build_command(build_command_environment)
    assert result.returncode == 3
    assert message in result.stdout + result.stderr
    assert not Path(build_command_environment["AZ_COMMAND_LOG"]).exists()


def test_build_release_dispatcher_rejects_invalid_version(
    build_command_environment: dict[str, str],
) -> None:
    build_command_environment["CP_RELEASE_NUMBER"] = ".invalid"
    result = subprocess.run(  # noqa: S603
        [require_tool("bash"), str(ROOT / "deploy.sh"), "build-release"],
        capture_output=True,
        check=False,
        text=True,
        env=build_command_environment,
        timeout=30,
    )
    assert result.returncode == 3
    assert [line for line in result.stdout.splitlines() if line.startswith("RESULT ")] == [
        "RESULT command=build-release status=preflight exit=3"
    ]
    assert not Path(build_command_environment["AZ_COMMAND_LOG"]).exists()


def test_build_release_dispatcher_rejects_invalid_repository(
    build_command_environment: dict[str, str],
) -> None:
    build_command_environment["CP_SOURCE_REPOSITORY"] = "team/project"
    result = subprocess.run(  # noqa: S603
        [require_tool("bash"), str(ROOT / "deploy.sh"), "build-release"],
        capture_output=True,
        check=False,
        text=True,
        env=build_command_environment,
        timeout=30,
    )
    assert result.returncode == 3
    assert [line for line in result.stdout.splitlines() if line.startswith("RESULT ")] == [
        "RESULT command=build-release status=preflight exit=3"
    ]
    assert not Path(build_command_environment["AZ_COMMAND_LOG"]).exists()


def test_build_release_remote_read_failure(
    build_command_environment: dict[str, str],
) -> None:
    build_command_environment["FAKE_GIT_FAILURE"] = "ls-remote https://example.org/team/project.git"
    result = _run_build_command(build_command_environment)
    assert result.returncode == 1
    assert "The source remote could not be read." in result.stdout
    assert not Path(build_command_environment["AZ_COMMAND_LOG"]).exists()


def test_build_release_retries_transient_remote_failure(
    build_command_environment: dict[str, str], tmp_path: Path
) -> None:
    environment = build_command_environment
    environment["FAKE_GIT_LOG"] = str(tmp_path / "git-count")
    environment["FAKE_GIT_TRANSIENT"] = "1"
    _write_executable(
        Path(environment["PATH"].split(os.pathsep)[0]) / "sleep", "#!/bin/sh\nexit 0\n"
    )
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(environment["FAKE_GIT_LOG"]).read_text() == "2"


def test_build_release_source_preflight_with_git_repository(
    build_command_environment: dict[str, str], tmp_path: Path
) -> None:
    git = require_tool("git")
    checkout = tmp_path / "source"
    remote = tmp_path / "remote.git"
    subprocess.run([git, "init", "-q", str(checkout)], check=True)  # noqa: S603
    subprocess.run([git, "init", "-q", "--bare", str(remote)], check=True)  # noqa: S603
    (checkout / "source.txt").write_text("source\n", encoding="utf-8")
    subprocess.run([git, "-C", str(checkout), "add", "source.txt"], check=True)  # noqa: S603
    tree = subprocess.check_output(  # noqa: S603
        [git, "-C", str(checkout), "write-tree"], text=True
    ).strip()
    commit = subprocess.run(  # noqa: S603
        [
            git,
            "-C",
            str(checkout),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit-tree",
            tree,
        ],
        input="fixture\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run([git, "-C", str(checkout), "update-ref", "HEAD", commit], check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        [git, "--git-dir", str(remote), "fetch", "-q", str(checkout), f"{commit}:refs/heads/main"],
        check=True,
    )
    subprocess.run(  # noqa: S603
        [git, "-C", str(checkout), "remote", "add", "origin", "git@example.org:team/project.git"],
        check=True,
    )
    fake_git = Path(build_command_environment["PATH"].split(os.pathsep)[0]) / "git"
    _write_executable(
        fake_git,
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:1] == ['-C']: args[1] = os.environ['FAKE_GIT_CHECKOUT']\n"
        "if args[:1] == ['ls-remote']: args[-1] = os.environ['FAKE_GIT_REMOTE']\n"
        "os.execv(os.environ['FAKE_REAL_GIT'], [os.environ['FAKE_REAL_GIT'], *args])\n",
    )
    environment = build_command_environment
    environment.update(
        FAKE_REAL_GIT=git,
        FAKE_GIT_CHECKOUT=str(checkout),
        FAKE_GIT_REMOTE=str(remote),
        AZ_RECEIPT_COMMIT=commit,
    )
    environment.pop("CP_RELEASE_NUMBER")
    environment["CP_MAX_MINUTES"] = "0"
    interrupted = subprocess.run(  # noqa: S603
        [require_tool("bash"), str(ROOT / "deploy.sh"), "build-release"],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        timeout=30,
    )
    assert interrupted.returncode == 75
    resume = re.search(
        r'resume="CP_RELEASE_NUMBER=([A-Za-z0-9._-]+) CP_SOURCE_COMMIT=([0-9a-f]{40}) '
        r'CP_SOURCE_REPOSITORY=(https://example\.org/team/project\.git) build-release"',
        interrupted.stdout,
    )
    assert resume is not None
    environment.pop("CP_MAX_MINUTES")
    environment["CP_RELEASE_NUMBER"] = VERSION
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8")
    assert "arg1=https://example.org/team/project.git" in calls
    assert f"arg2={commit}" in calls
    Path(environment["AZ_COMMAND_LOG"]).unlink()
    later = subprocess.run(  # noqa: S603
        [
            git,
            "-C",
            str(checkout),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit-tree",
            tree,
            "-p",
            commit,
        ],
        input="later\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(  # noqa: S603
        [git, "--git-dir", str(remote), "fetch", "-q", str(checkout), f"{later}:refs/heads/main"],
        check=True,
    )
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    Path(environment["AZ_COMMAND_LOG"]).unlink()
    (checkout / "result.md").write_text("output\n", encoding="utf-8")
    result = _run_build_command(environment)
    assert result.returncode == 3
    assert "Source tree is not clean." in result.stdout
    assert not Path(environment["AZ_COMMAND_LOG"]).exists()
    (checkout / "result.md").unlink()
    (checkout / "source.txt").write_text("changed\n", encoding="utf-8")
    result = _run_build_command(environment)
    assert result.returncode == 3
    assert "Source tree is not clean." in result.stdout
    assert not Path(environment["AZ_COMMAND_LOG"]).exists()
    subprocess.run([git, "-C", str(checkout), "update-ref", "HEAD", later], check=True)  # noqa: S603
    (checkout / "source.txt").write_text("source\n", encoding="utf-8")
    environment["CP_RELEASE_NUMBER"] = resume.group(1)
    environment["CP_SOURCE_COMMIT"] = resume.group(2)
    environment["CP_SOURCE_REPOSITORY"] = resume.group(3)
    environment["AZ_RECEIPT_VERSION"] = resume.group(1)
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Version: {resume.group(1)}" in result.stdout


def test_build_release_resume_preserves_derived_version(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    environment.pop("CP_RELEASE_NUMBER")
    environment["CP_MAX_MINUTES"] = "1"
    fake_bin = Path(environment["PATH"].split(os.pathsep)[0])
    real_date = require_tool("date")
    _write_executable(
        fake_bin / "date",
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "if sys.argv[1:] == ['+%s']:\n"
        "    counter = Path(os.environ['DATE_CALLS'])\n"
        "    calls = int(counter.read_text()) + 1 if counter.exists() else 1\n"
        "    counter.write_text(str(calls))\n"
        "    print(200 if calls >= 5 else 100)\n"
        "elif sys.argv[1:] == ['-u', '+%Y%m%d%H%M']:\n"
        "    print('202612231234')\n"
        "else:\n"
        f"    os.execv({real_date!r}, [{real_date!r}, *sys.argv[1:]])\n",
    )
    environment["DATE_CALLS"] = str(fake_bin / "date-calls")
    bash = require_tool("bash")
    dispatcher = ROOT / "deploy.sh"
    result = subprocess.run(  # noqa: S603
        [bash, str(dispatcher), "build-release"],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        timeout=30,
    )
    version = "0123456-202612231234"
    assert result.returncode == 75, result.stdout + result.stderr
    repository = "https://example.org/team/project.git"
    assert (
        f"RESULT command=build-release status=incomplete exit=75 "
        f'resume="CP_RELEASE_NUMBER={version} CP_SOURCE_COMMIT={COMMIT} '
        f'CP_SOURCE_REPOSITORY={repository} build-release"'
    ) in result.stdout
    environment.pop("CP_MAX_MINUTES")
    environment["CP_RELEASE_NUMBER"] = version
    environment["CP_SOURCE_COMMIT"] = COMMIT
    environment["CP_SOURCE_REPOSITORY"] = repository
    environment["FAKE_SOURCE_COMMIT"] = "b" * 40
    environment["FAKE_REMOTE_COMMIT"] = COMMIT
    environment["AZ_RECEIPT_VERSION"] = version
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Version: {version}" in result.stdout


def test_build_release_command_starts_and_deallocates_only_deallocated_machine(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert sum(call[:2] == ["vm", "start"] for call in calls) == 1
    assert sum(call[:2] == ["vm", "deallocate"] for call in calls) == 1

    Path(environment["AZ_COMMAND_LOG"]).unlink()
    environment["AZ_MACHINE_STATE"] = "PowerState/running"
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert not any(call[:2] == ["vm", "start"] for call in calls)
    assert not any(call[:2] == ["vm", "deallocate"] for call in calls)


def test_build_release_waits_for_an_existing_run_command(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    existing = {
        "properties": {
            "provisioningState": "Succeeded",
            "instanceView": {"executionState": "Running"},
        }
    }
    Path(environment["AZ_COMMAND_LOG"] + ".cp-build-release").write_text(
        json.dumps(existing), encoding="utf-8"
    )
    environment["AZ_EXISTING_RUNNING_COMMAND"] = "cp-build-release"

    result = _run_build_command(environment)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "Waiting for existing VM Run Command cp-build-release before starting build-release."
        in result.stdout + result.stderr
    )
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    command_waits = [
        index
        for index, call in enumerate(calls)
        if call[:3] == ["vm", "run-command", "show"]
        and call[call.index("--run-command-name") + 1] == "cp-build-release"
    ]
    tools_create = next(
        index
        for index, call in enumerate(calls)
        if call[:3] == ["vm", "run-command", "create"]
        and call[call.index("--run-command-name") + 1] == "cp-build-tools"
    )
    assert len(command_waits) >= 2
    assert command_waits[1] < tools_create


def test_build_release_does_not_wait_for_unrecognised_run_command_state(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    Path(environment["AZ_COMMAND_LOG"] + ".cp-unknown").write_text(
        json.dumps({"properties": {"provisioningState": "Succeeded", "instanceView": {}}}),
        encoding="utf-8",
    )

    result = _run_build_command(environment)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (result.stdout + result.stderr).count(
        "VM Run Command cp-unknown has unrecognised state; proceeding without waiting."
    ) == 1


def test_build_machine_lease_refuses_concurrent_cli_use(
    tmp_path: Path,
) -> None:
    library = ROOT / "scripts/azure-ops.d/lib.sh"
    bash = require_tool("bash")
    environment = os.environ | {
        "CP_LIBRARY": str(library),
        "CP_BUILD_MACHINE_LEASE_DIR": str(tmp_path),
    }
    first = subprocess.Popen(  # noqa: S603
        [
            bash,
            "-c",
            'source "$CP_LIBRARY"; cp_build_machine_lease rg-platform vm-build; echo held; read -r',
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=environment,
    )
    assert first.stdout is not None
    assert first.stdout.readline().strip() == "held"
    second = subprocess.run(  # noqa: S603
        [
            bash,
            "-c",
            'source "$CP_LIBRARY"; cp_build_machine_lease rg-platform vm-build',
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
        timeout=10,
    )
    if first.stdin is not None:
        first.stdin.write("\n")
        first.stdin.flush()
    assert first.wait(timeout=10) == 0
    assert second.returncode == 75
    assert "already leased" in second.stderr


def test_build_machine_lease_is_available_to_child_bash(
    tmp_path: Path,
) -> None:
    library = ROOT / "scripts/azure-ops.d/lib.sh"
    bash = require_tool("bash")
    result = subprocess.run(  # noqa: S603
        [
            bash,
            "-c",
            'source "$CP_LIBRARY"; cp_build_machine_lease rg-platform vm-build; '
            "bash -c 'source \"$CP_LIBRARY\"; cp_build_machine_lease rg-platform vm-build'; "
            "if bash -c 'source \"$CP_LIBRARY\"; cp_build_machine_lease rg-platform vm-other'; "
            'then exit 9; else status=$?; [ "$status" -eq 1 ]; fi',
        ],
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "CP_LIBRARY": str(library),
            "CP_BUILD_MACHINE_LEASE_DIR": str(tmp_path),
        },
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already holds a lease for another build machine" in result.stderr


@pytest.mark.parametrize(
    ("resource_group", "machine"),
    [("", "vm-build"), ("rg-platform", "invalid/name")],
)
def test_build_machine_lease_invalid_names_return_one(resource_group: str, machine: str) -> None:
    library = ROOT / "scripts/azure-ops.d/lib.sh"
    bash = require_tool("bash")
    result = subprocess.run(  # noqa: S603
        [
            bash,
            "-c",
            'source "$CP_LIBRARY"; cp_build_machine_lease "$RESOURCE_GROUP" "$MACHINE"',
        ],
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "CP_LIBRARY": str(library),
            "RESOURCE_GROUP": resource_group,
            "MACHINE": machine,
        },
        check=False,
        timeout=10,
    )
    assert result.returncode == 1
    assert "invalid resource group or VM name" in result.stderr


def test_build_release_command_passes_parameters_and_prints_tables_without_identifiers(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "| Image | Digest reference | Critical | High | Medium | Low | Unknown |" in result.stdout
    )
    assert "| Artefact | Tag | Digest |" in result.stdout
    assert f"| release (invalid signature) | {VERSION}-invalid | sha256:" in result.stdout
    assert f"Version: {VERSION}" in result.stdout
    assert "11111111-2222-3333-4444-555555555555" not in result.stdout
    assert not re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", result.stdout, re.IGNORECASE)

    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    build_call = next(
        call
        for call in calls
        if call[:3] == ["vm", "run-command", "create"]
        and call[call.index("--run-command-name") + 1] == "cp-build-release"
    )
    parameters = build_call[build_call.index("--parameters") + 1 :]
    assert parameters == [
        "arg1=https://example.org/team/project.git",
        f"arg2={COMMIT}",
        f"arg3={VERSION}",
        f"arg4={REGISTRY}",
        "arg5=sample-vault",
        "arg6=release-signing",
        "arg7=platform-signing",
        f"arg8={CLIENT_ID}",
    ]
    assert build_call[build_call.index("--async-execution") + 1] == "true"
    assert build_call[build_call.index("--timeout-in-seconds") + 1] == "86400"


def test_twelve_image_receipt_and_digest_markers_fit_run_command_output_limit(
    build_command_environment: dict[str, str],
) -> None:
    environment = build_command_environment
    environment["AZ_RECEIPT_IMAGE_COUNT"] = "12"
    result = _run_build_command(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    response = json.loads(
        Path(environment["AZ_COMMAND_LOG"] + ".cp-build-release").read_text(encoding="utf-8")
    )
    guest_output = response["properties"]["instanceView"]["output"]
    lines = guest_output.splitlines()
    receipt_index = next(index for index, line in enumerate(lines) if line.startswith("{"))
    retained_output = "\n".join(lines[receipt_index:]) + "\n"
    assert len(retained_output.encode("utf-8")) <= 4096
    assert sum(line.startswith("BUILD_DIGEST ") for line in lines[receipt_index:]) == 17
    assert lines[-1] == "BUILD_COMMIT " + COMMIT[:12]


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("AZ_RECEIPT_VERSION", "7654321-42"),
        ("AZ_RECEIPT_COMMIT", "fedcba9876543210fedcba9876543210fedcba98"),
        ("AZ_RECEIPT_PLATFORM_DIGEST", "not-a-digest"),
        ("AZ_RECEIPT_INVALID_RELEASE_DIGEST", "not-a-digest"),
    ],
)
def test_build_release_command_refuses_wrong_receipt(
    build_command_environment: dict[str, str],
    setting: str,
    value: str,
) -> None:
    environment = build_command_environment
    environment[setting] = value
    result = _run_build_command(environment)
    assert result.returncode == 1
    expected_message = (
        "different commit"
        if setting == "AZ_RECEIPT_COMMIT"
        else "malformed digest marker"
        if "DIGEST" in setting
        else "invalid summary"
    )
    assert expected_message in result.stdout


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("malformed", "malformed digest marker"),
        ("missing", "no digest markers"),
        ("missing-commit", "missing or duplicate commit marker"),
    ],
)
def test_build_release_command_rejects_malformed_or_missing_digest_markers(
    build_command_environment: dict[str, str],
    mode: str,
    message: str,
) -> None:
    build_command_environment["AZ_RECEIPT_MARKER_MODE"] = mode
    result = _run_build_command(build_command_environment)
    assert result.returncode == 1
    assert message in result.stdout


@pytest.mark.parametrize("step", ["login", "scan and bill of materials"])
def test_build_release_command_reports_failed_step_diagnostics(
    build_command_environment: dict[str, str],
    step: str,
) -> None:
    environment = build_command_environment
    environment["AZ_BUILD_STEP_FAILURE"] = step
    result = _run_build_command(environment)
    assert result.returncode == 1
    assert f"Release build failed in the step {step}." in result.stdout
    assert "failed step diagnostic" in result.stdout
    calls = [
        json.loads(line)
        for line in Path(environment["AZ_COMMAND_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert any(call[:2] == ["acr", "show"] for call in calls) is (step == "login")
    if step == "login":
        assert "| private endpoint connections | none |" in result.stdout
        assert "| private DNS record | missing |" in result.stdout
        assert "| build machine route | unavailable |" in result.stdout
        assert (
            result.stdout.index("failed step diagnostic")
            < result.stdout.index("| Registry path | State |")
            < result.stdout.index("Release build failed in the step login.")
        )
        report_index = next(i for i, call in enumerate(calls) if call[:2] == ["acr", "show"])
        cleanup_index = next(i for i, call in enumerate(calls) if call[:2] == ["vm", "deallocate"])
        assert report_index < cleanup_index
    else:
        assert "Registry path" not in result.stdout
    for private_value in (REGISTRY, "private-registry", "/subscriptions/", "vm-build"):
        assert private_value not in result.stdout + result.stderr
