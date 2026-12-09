"""Tests for renewing secrets while resuming a configured Tier B site."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

from tests.infra.test_tier_b_site_commands import ROOT, RUN, _full_site_environment


def test_suspended_configured_site_refreshes_only_registry_pull_secret(tmp_path: Path) -> None:
    env = _full_site_environment(
        tmp_path,
        site_state="Succeeded",
        configured=True,
        suspended=True,
    )
    kube_state_path = Path(env["KUBE_STATE"])
    kube_state = json.loads(kube_state_path.read_text(encoding="utf-8"))
    namespaces = (
        "flux-system",
        "kyverno",
        "decision-service",
        "workflow-host",
        "tool-gateway",
        "connector-host",
        "action-executor",
        "boundary-gateway",
        "evaluation-runner",
        "model-serving",
        "local-data",
        "tier-a-tests",
        "release-check",
        "telemetry-collector",
    )
    kube_state["namespaces"] = [*namespaces, "cert-manager"]
    kube_state["secrets"] = {
        f"{namespace}/registry-pull": {"dockerconfigjson": f"old-{namespace}"}
        for namespace in namespaces
    } | {
        "cert-manager/operator-ca": {
            "tls.crt": "existing-operator-ca",
            "tls.key": "existing-operator-key",
        },
        "local-data/sql-tls": {"ca.crt": "existing-sql-ca"},
        "local-data/unit-logins": {
            name: f"existing-{name}"
            for name in (
                "decision-service",
                "workflow-host",
                "tool-gateway",
                "connector-host",
                "action-executor",
                "boundary-gateway",
                "evaluation-runner",
                "log-verifier",
            )
        },
        **{
            f"{namespace}/database": {"connection-string": f"existing-{namespace}-database"}
            for namespace in (
                "decision-service",
                "workflow-host",
                "tool-gateway",
                "connector-host",
                "action-executor",
                "boundary-gateway",
            )
        },
        "decision-service/ledger-verification-database": {
            "connection-string": "existing-ledger-database"
        },
        "local-data/sql-admin": {"connection-string": "existing-sql-admin"},
        "local-data/sql-server-tls": {
            "tls.key": "FAKE_SQL_SERVER_PRIVATE_KEY",
            "tls.crt": "FAKE_SQL_SERVER_CERT",
            "ca.crt": "FAKE_OPERATOR_CA_CERT",
        },
        "decision-service/run-token-signing": {"private.pem": "FAKE_SIGNING_PRIVATE_KEY"},
        "tool-gateway/run-token-verification": {"public.pem": "FAKE_SIGNING_PUBLIC_KEY"},
        "flux-system/unrelated": {"value": "unchanged"},
    }
    kube_state_path.write_text(json.dumps(kube_state), encoding="utf-8")
    original_secrets = json.loads(json.dumps(kube_state["secrets"]))

    kubectl_path = Path(env["PATH"].split(os.pathsep)[0]) / "kubectl"
    kubectl_source = kubectl_path.read_text(encoding="utf-8")
    kubectl_source = kubectl_source.replace(
        'print("apiVersion: v1")',
        'print(json.dumps({"metadata": {"name": name, "namespace": namespace}, "data": data}))',
    )
    kubectl_source = kubectl_source.replace(
        '        save()\nelif args[:1] == ["wait"]:',
        '        save()\n'
        '    elif manifest.startswith("{"):\n'
        '        secret = json.loads(manifest)\n'
        '        key = secret["metadata"]["namespace"] + "/" + secret["metadata"]["name"]\n'
        '        state["secrets"][key] = secret["data"]\n'
        '        save()\nelif args[:1] == ["wait"]:',
    )
    kubectl_path.write_text(kubectl_source, encoding="utf-8")

    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr + result.stdout
    assert "| Operator secrets | Renewed |" in result.stdout
    assert "| Platform Flux configuration | Compliant |" in result.stdout
    assert result.stdout.index("| Operator secrets | Renewed |") < result.stdout.index(
        "| Platform Flux configuration | Compliant |"
    )

    azure_calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    credential_calls = [
        call for call in azure_calls if call[:4] == ["acr", "token", "credential", "generate"]
    ]
    assert len(credential_calls) == 1
    assert "--password1" in credential_calls[0]
    assert "--expiration-in-days" in credential_calls[0]

    kubectl_calls = [json.loads(line) for line in Path(env["KUBECTL_LOG"]).read_text().splitlines()]
    flux_registry_refresh = next(
        index
        for index, call in enumerate(kubectl_calls)
        if call[:4] == ["-n", "flux-system", "create", "secret"]
        and "registry-pull" in call
        and "--dry-run=client" in call
    )
    flux_wait_call = next(
        index
        for index, call in enumerate(azure_calls)
        if call[:3] == ["k8s-configuration", "flux", "list"]
    )
    secret_apply_call = max(
        index
        for index, call in enumerate(kubectl_calls)
        if call[:1] == ["apply"] and call[-2:] == ["-f", "-"]
    )
    assert flux_registry_refresh < secret_apply_call
    assert flux_wait_call > 0

    refreshed_state = json.loads(kube_state_path.read_text(encoding="utf-8"))
    refreshed_secrets = refreshed_state["secrets"]
    assert refreshed_secrets["flux-system/registry-pull"] != original_secrets[
        "flux-system/registry-pull"
    ]
    docker_config = json.loads(
        refreshed_secrets["flux-system/registry-pull"][".dockerconfigjson"]
    )
    auth = docker_config["auths"]["registry.azurecr.io"]["auth"]
    assert base64.b64decode(auth).decode() == "pull-token:FAKE_REGISTRY_TOKEN_PASSWORD"
    for name, value in original_secrets.items():
        if not name.endswith("/registry-pull"):
            assert refreshed_secrets[name] == value
