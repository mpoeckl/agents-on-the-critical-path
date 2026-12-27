# ruff: noqa: S603, S607

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path

from tests.infra.test_cloud_site import RUN, run_command
from tests.infra.test_cloud_site import fake_az as fake_az

ROOT = Path(__file__).resolve().parents[2]
WHATIF = ROOT / "scripts/azure-ops.d/site-whatif.sh"
UP = ROOT / "scripts/azure-ops.d/site-up.sh"


def test_site_whatif_summarises_types_and_selects_profiles(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    directory = Path(env["PATH"].split(":")[0])
    az = directory / "az"
    bicep = directory / "bicep"
    bicep.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$2" >> "$BICEP_LOG"
case "$2" in
  infra/sites/cloud/test.bicepparam) params='{"profile":"lean","agentPools":[]}' ;;
  infra/sites/cloud/gpu.bicepparam)
    params='{"profile":"gpu","agentPools":[{"name":"gpu","count":1}]}' ;;
  infra/sites/cloud/fidelity.bicepparam)
    params="$(jq -cn --arg gateway "$CP_PLATFORM_VPN_GATEWAY_ID" \\
      --arg proxy "$CP_EGRESS_PROXY_URL" --arg data "$CP_REGISTRY_DATA_HOST" \\
      '{profile:"fidelity",gateway:$gateway,proxy:$proxy,data:$data}')" ;;
  *) exit 1 ;;
esac
jq -n --arg params "$params" '{parametersJson: $params}'
""",
        encoding="utf-8",
    )
    env["BICEP_LOG"] = str(directory / "bicep.log")
    env["WHATIF_PARAMS"] = str(directory / "whatif-params.json")
    text = az.read_text(encoding="utf-8")
    text = text.replace(
        '  "stack group create")',
        '  "deployment group what-if")\n'
        '    if [ "${AZ_WHATIF_FAIL:-0}" != "0" ] || '
        '[ -f "${AZ_WHATIF_FAIL_ONCE:-/missing}" ]; then\n'
        '      rm -f "${AZ_WHATIF_FAIL_ONCE:-/missing}"\n'
        '      printf "%s\\n" "${AZ_WHATIF_ERROR:-}" >&2\n'
        "      exit 1\n"
        "    fi\n"
        "    for ((i=1; i<=$#; i++)); do\n"
        '      if [ "${!i}" = "--parameters" ]; then j=$((i+1)); path="${!j}"; '
        'cp "${path#@}" "$WHATIF_PARAMS"; fi\n'
        "    done\n"
        '    printf "%s\\n" "$AZ_WHATIF_RESULT"\n'
        "    ;;\n"
        '  "stack group create")',
    )
    az.write_text(text, encoding="utf-8")
    prefix = "/subscriptions/sub/resourceGroups/private/providers/Microsoft.Network"
    env["AZ_WHATIF_RESULT"] = json.dumps(
        {
            "changes": [
                {"resourceId": prefix + "/virtualNetworks/one", "changeType": "Create"},
                {"resourceId": prefix + "/virtualNetworks/two", "changeType": "Create"},
                {"resourceId": prefix + "/virtualNetworks/one/subnets/a", "changeType": "Modify"},
            ]
        }
    )
    result = run_command(WHATIF, env, "lean")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Microsoft.Network/virtualNetworks | Create | 2 |" in result.stdout
    assert "| Microsoft.Network/virtualNetworks/subnets | Modify | 1 |" in result.stdout
    assert "private" not in result.stdout and "/one" not in result.stdout
    assert "--no-pretty-print" in log.read_text(encoding="utf-8")
    assert "rest --method put" not in log.read_text(encoding="utf-8")
    assert json.loads(Path(env["WHATIF_PARAMS"]).read_text()) == {
        "profile": "lean",
        "agentPools": [],
    }
    result = run_command(WHATIF, env, "gpu")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(Path(env["WHATIF_PARAMS"]).read_text()) == {
        "profile": "gpu",
        "agentPools": [{"name": "gpu", "count": 1}],
    }
    assert Path(env["BICEP_LOG"]).read_text().splitlines() == [
        "infra/sites/cloud/test.bicepparam",
        "infra/sites/cloud/gpu.bicepparam",
    ]
    result = run_command(WHATIF, env, "fidelity")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "uses stand-in values" in result.stdout
    parameters = json.loads(Path(env["WHATIF_PARAMS"]).read_text())
    sql_password = parameters.pop("sqlAdminPassword")["value"]
    vpn_key = parameters.pop("vpnSharedKey")["value"]
    assert re.fullmatch(r"[A-Za-z0-9!@#$%^&*()\-_+?]{48}", sql_password)
    assert any(character.islower() for character in sql_password)
    assert any(character.isupper() for character in sql_password)
    assert any(character.isdigit() for character in sql_password)
    assert any(not character.isalnum() for character in sql_password)
    assert re.fullmatch(r"[A-Za-z0-9]{48}", vpn_key)
    assert parameters == {
        "profile": "fidelity",
        "gateway": (
            "/subscriptions/sub/resourceGroups/rg-platform/providers/"
            "Microsoft.Network/virtualNetworkGateways/vpngw-cp-fidelity-abcd1234"
        ),
        "proxy": "http://10.40.2.4:8080",
        "data": "registry.region.data.azurecr.io",
    }
    assert "rg-platform" not in result.stdout and "abcd1234" not in result.stdout
    assert "rest --method put" not in log.read_text(encoding="utf-8")
    env["AZ_VPN_GATEWAY_ID"] = parameters["gateway"].replace("abcd1234", "real1234")
    env["AZ_PROXY_URL"] = "http://10.40.2.5:8080"
    result = run_command(WHATIF, env, "fidelity")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stand-in" not in result.stdout
    parameters = json.loads(Path(env["WHATIF_PARAMS"]).read_text())
    assert parameters["gateway"] == env["AZ_VPN_GATEWAY_ID"]
    assert parameters["proxy"] == env["AZ_PROXY_URL"]
    assert "real1234" not in result.stdout and "10.40.2.5" not in result.stdout
    env["AZ_PROXY_URL"] = ""
    assert run_command(WHATIF, env, "fidelity").returncode == 1
    assert run_command(WHATIF, env, "unknown").returncode == 1
    env["AZ_WHATIF_FAIL"] = "1"
    result = run_command(WHATIF, env, "lean")
    assert result.returncode == 1
    assert "Site what-if failed." in result.stdout
    env["AZ_WHATIF_ERROR"] = "\n".join(
        [
            "ERROR: (InvalidTemplateDeployment) The deployment is not valid. "
            "The tracking id is 'tracking-value'.",
            "Code: InvalidTemplateDeployment",
            "Message: The deployment is not valid.",
            "Exception Details:\t(SkuNotAvailable) The size-value is not available.",
            "\tCode: SkuNotAvailable",
            "\tMessage: The size-value is not available.",
        ]
    )
    result = run_command(WHATIF, env, "gpu")
    assert result.returncode == 1
    assert "Site what-if failed: InvalidTemplateDeployment, SkuNotAvailable." in result.stdout
    assert "stand-in" not in result.stdout
    assert "tracking-value" not in result.stdout and "size-value" not in result.stdout
    env["AZ_WHATIF_ERROR"] = "\n".join(
        [
            "ERROR: InvalidTemplateDeployment - The deployment is not valid. "
            "The tracking id is 'tracking-value'.",
            "QuotaExceeded - Exceeds the quota of size-value.",
        ]
    )
    result = run_command(WHATIF, env, "gpu")
    assert result.returncode == 1
    assert "stand-in size Standard_D4s_v6" in result.stdout
    assert "Site what-if failed: InvalidTemplateDeployment, QuotaExceeded." in result.stdout
    assert "tracking-value" not in result.stdout and "size-value" not in result.stdout
    env["AZ_WHATIF_FAIL"] = "0"
    fail_once = directory / "whatif-fail-once"
    env["AZ_WHATIF_FAIL_ONCE"] = str(fail_once)
    fail_once.write_text("", encoding="utf-8")
    result = run_command(WHATIF, env, "lean")
    assert result.returncode == 1
    assert "Site what-if failed: InvalidTemplateDeployment, QuotaExceeded." in result.stdout
    assert "stand-in" not in result.stdout
    env["AZ_WHATIF_ERROR"] = "\n".join(
        [
            "ERROR: InvalidTemplateDeployment - The deployment is not valid. "
            "The tracking id is 'tracking-value'.",
            "RequestDisallowedByPolicy - The size-value was disallowed by policy.",
        ]
    )
    fail_once.write_text("", encoding="utf-8")
    result = run_command(WHATIF, env, "gpu")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "refused the gpu profile with InvalidTemplateDeployment, RequestDisallowedByPolicy"
        in result.stdout
    )
    assert "stand-in size Standard_D4s_v6 for the GPU agent" in result.stdout
    assert "| Microsoft.Network/virtualNetworks | Create | 2 |" in result.stdout
    assert json.loads(Path(env["WHATIF_PARAMS"]).read_text()) == {
        "profile": "gpu",
        "agentPools": [{"name": "gpu", "count": 1, "size": "Standard_D4s_v6"}],
    }
    assert "tracking-value" not in result.stdout and "size-value" not in result.stdout
    del env["AZ_WHATIF_ERROR"], env["AZ_WHATIF_FAIL_ONCE"]
    env["AZ_WHATIF_RESULT"] = '{"changes":[]}'
    assert run_command(WHATIF, env, "lean").returncode == 0
    env["AZ_WHATIF_RESULT"] = '{"changes":[{"resourceId":"/invalid","changeType":"Create"}]}'
    assert run_command(WHATIF, env, "lean").returncode == 1
    env["AZ_PLATFORM_STATE"] = "Failed"
    assert run_command(WHATIF, env, "lean").returncode == 1
    env["AZ_PLATFORM_STATE"] = "Succeeded"
    env["AZ_CLOUD_VNET_ID"] = ""
    assert run_command(WHATIF, env, "lean").returncode == 1


def test_site_up_writes_join_secret_before_stack_and_removes_files(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    directory = Path(env["PATH"].split(":")[0])
    az = directory / "az"
    text = az.read_text(encoding="utf-8")
    text = text.replace(
        '  "stack group create")',
        '  "rest --method put")\n'
        "    for ((i=1; i<=$#; i++)); do\n"
        '      if [ "${!i}" = "--body" ]; then j=$((i+1)); body="${!j}"; body="${body#@}"; fi\n'
        "    done\n"
        '    stat -c "%a" "$body" > "$AZ_SECRET_MODE"\n'
        '    cp "$body" "$AZ_SECRET_COPY"\n'
        '    printf "%s\\n" "$body" > "$AZ_SECRET_PATH"\n'
        "    ;;\n"
        '  "stack group create")',
    )
    az.write_text(text, encoding="utf-8")
    env["AZ_SECRET_COPY"] = str(directory / "copy")
    env["AZ_SECRET_MODE"] = str(directory / "mode")
    env["AZ_SECRET_PATH"] = str(directory / "path")
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    body = json.loads(Path(env["AZ_SECRET_COPY"]).read_text(encoding="utf-8"))["properties"]
    token = body["value"]
    assert re.fullmatch(r"[A-Za-z0-9]{48}", token)
    assert body["contentType"] == "text/plain"
    assert body["attributes"]["enabled"]
    assert abs(body["attributes"]["exp"] - time.time() - 86400) < 60
    assert Path(env["AZ_SECRET_MODE"]).read_text(encoding="utf-8").strip() == "600"
    assert not Path(Path(env["AZ_SECRET_PATH"]).read_text(encoding="utf-8").strip()).exists()
    commands = log.read_text(encoding="utf-8")
    assert commands.index("rest --method put") < commands.index("stack group create")
    assert token not in commands and token not in result.stdout + result.stderr


def test_fidelity_site_up_writes_run_secrets_once_and_uses_key_vault_references(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    directory = Path(env["PATH"].split(":")[0])
    az = directory / "az"
    text = az.read_text(encoding="utf-8").replace(
        '  "stack group create")',
        '  "rest --method put")\n'
        "    for ((i=1; i<=$#; i++)); do\n"
        '      if [ "${!i}" = "--url" ]; then j=$((i+1)); url="${!j}"; '
        'name="${url##*/secrets/}"; name="${name%%\\?*}"; fi\n'
        '      if [ "${!i}" = "--body" ]; then j=$((i+1)); body="${!j}"; body="${body#@}"; fi\n'
        "    done\n"
        '    mkdir -p "$AZ_SECRET_DIR"; cp "$body" "$AZ_SECRET_DIR/$name"; '
        'printf "%s\\n" "$name" >> "$AZ_SECRET_NAMES"\n'
        "    ;;\n"
        '  "stack group create")',
    )
    az.write_text(text, encoding="utf-8")
    env["AZ_SECRET_DIR"] = str(directory / "secrets")
    env["AZ_SECRET_NAMES"] = str(directory / "secret-names")
    env["AZ_SITE_PARAMETERS_COPY"] = str(directory / "site-parameters.json")
    result = run_command(UP, env, RUN, "fidelity")
    assert result.returncode == 0, result.stdout + result.stderr
    names = Path(env["AZ_SECRET_NAMES"]).read_text().splitlines()
    assert names == [f"site-{RUN}-join", f"site-{RUN}-sql", f"site-{RUN}-vpn"]
    documents = {
        name: json.loads((Path(env["AZ_SECRET_DIR"]) / name).read_text())["properties"]
        for name in names
    }
    assert len({document["attributes"]["exp"] for document in documents.values()}) == 1
    sql_password = documents[f"site-{RUN}-sql"]["value"]
    assert len(sql_password) >= 32
    assert any(character.islower() for character in sql_password)
    assert any(character.isupper() for character in sql_password)
    assert any(character.isdigit() for character in sql_password)
    assert any(not character.isalnum() for character in sql_password)
    assert re.fullmatch(r"[A-Za-z0-9]{48}", documents[f"site-{RUN}-vpn"]["value"])
    parameters = json.loads(Path(env["AZ_SITE_PARAMETERS_COPY"]).read_text())
    vault_id = env["AZ_KEY_VAULT_ID"]
    for parameter, name in (
        ("sqlAdminPassword", f"site-{RUN}-sql"),
        ("vpnSharedKey", f"site-{RUN}-vpn"),
    ):
        assert parameters[parameter] == {
            "reference": {"keyVault": {"id": vault_id}, "secretName": name}
        }
    commands = log.read_text(encoding="utf-8")
    assert commands.index("rest --method put") < commands.index("stack group create")
    assert sql_password not in commands and sql_password not in result.stdout + result.stderr


def test_site_up_keeps_existing_run_token_or_refuses_expired_secret(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    az = Path(env["PATH"].split(":")[0]) / "az"
    text = az.read_text(encoding="utf-8").replace(
        '  "stack group create")',
        '  "resource show "*) printf "%s\\n" "$AZ_EXPIRY" ;;\n  "stack group create")',
    )
    az.write_text(text, encoding="utf-8")
    env["AZ_SITE_STACKS"] = json.dumps(
        [{"name": f"cp-site-{RUN}", "provisioningState": "Succeeded"}]
    )
    env["AZ_EXPIRY"] = str(int(time.time()) + 3600)
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert "resource show --ids" in commands
    assert "rest --method put" not in commands
    assert "stack group create" in commands

    log.unlink()
    env["AZ_EXPIRY"] = "0"
    expired = run_command(UP, env, RUN)
    assert expired.returncode == 1
    assert "missing or expired" in expired.stdout
    commands = log.read_text(encoding="utf-8")
    assert "rest --method put" not in commands
    assert "stack group create" not in commands


def test_site_up_keeps_the_cluster_configuration_of_a_configured_run(
    fake_az: tuple[dict[str, str], Path],
    tmp_path: Path,
) -> None:
    env, log = fake_az
    az = Path(env["PATH"].split(":")[0]) / "az"
    text = az.read_text(encoding="utf-8").replace(
        '  "stack group create")',
        '  "resource show "*) printf "%s\\n" "$AZ_EXPIRY" ;;\n  "stack group create")',
    )
    az.write_text(text, encoding="utf-8")
    env["AZ_SITE_STACKS"] = json.dumps(
        [{"name": f"cp-site-{RUN}", "provisioningState": "Succeeded"}]
    )
    env["AZ_EXPIRY"] = str(int(time.time()) + 3600)
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_STATE"] = "succeeded"
    pem = b"-----BEGIN PUBLIC KEY-----\nMFkw\n-----END PUBLIC KEY-----\n"
    key = base64.b64encode(pem).decode()

    def configuration(name: str, repository: str) -> dict[str, object]:
        return {
            "name": name,
            "complianceState": "Compliant",
            "properties": {
                "ociRepository": {
                    "url": f"oci://registry.azurecr.io/releases/{repository}",
                    "repositoryRef": {"tag": "0123456-1", "digest": "sha256:" + "a" * 64},
                    "verify": {"verificationConfig": {"cosign.pub": key}},
                }
            },
        }

    env["AZ_FLUX_CONFIGURATIONS"] = json.dumps(
        [
            configuration("platform", "platform"),
            configuration("release-workflow-host", "local-zone"),
        ]
    )
    release_stub = tmp_path / "release-summary.sh"
    release_stub.write_text(
        """cp_release_summary() {
  printf '%s\\n' '{"platformRepository":"oci://registry/releases/platform","releaseRepository":"oci://registry/releases/local-zone","platformArtefact":{"tag":"v1"},"releaseArtefact":{"tag":"v1"},"platformPublicKey":"platform-key","releasePublicKey":"release-key"}'
}
""",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(release_stub)

    result = run_command(UP, env, RUN, "abcdef0-1")
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert "stack group delete" not in commands
    assert "resource delete" not in commands
    parameters = [line for line in commands.splitlines() if line.startswith("build-params:")]
    assert parameters[:2] == ["build-params:false::false:{}"] * 2
    parameters = parameters[2:]
    assert len(parameters) == 3
    assert parameters[0].startswith("build-params:true:")
    assert ":false:" in parameters[0]
    assert '"platformRepository":"oci://registry.azurecr.io/releases/platform"' in parameters[0]
    assert '"releaseArtefact":{"tag":"0123456-1","digest":"sha256:' in parameters[0]
    assert "-----BEGIN PUBLIC KEY-----" in parameters[0]
    assert parameters[1].startswith("build-params:true:https://issuer.test:true:")
    assert '"platformArtefact":{"tag":"v1"}' in parameters[1]
    assert parameters[2].startswith("build-params:true:https://issuer.test:false:")
    assert "| phase one (infrastructure) | Succeeded |" in result.stdout

    log.unlink()
    env["AZ_SITE_STATE"] = "Failed"
    env["AZ_RETRY_BASELINE"] = Path(f"{log}.creates").read_text().strip()
    text = az.read_text(encoding="utf-8").replace(
        'state="${AZ_SITE_STATE:-Succeeded}"',
        'state="${AZ_SITE_STATE:-Succeeded}"\n'
        '        if [ "$counter" -gt "${AZ_RETRY_BASELINE:-999}" ]; '
        "then state=Succeeded; fi",
    )
    az.write_text(text, encoding="utf-8")
    retry = run_command(UP, env, RUN, "abcdef0-1")
    assert retry.returncode == 0, retry.stdout + retry.stderr
    parameters = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.startswith("build-params:")
    ]
    assert parameters[:3] == ["build-params:false::false:{}"] * 3
