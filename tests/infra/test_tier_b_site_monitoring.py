"""Tests for read-only Tier B site monitoring diagnostics."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tests.infra.test_tier_b_site_diagnostics_command import (
    ROOT,
    RUN,
    _calls,
    _environment,
    _kubectl_calls,
    _model_pod,
    _run,
)


def _shell(
    script: str, env: dict[str, str], *, timeout: int = 30
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=timeout,
    )


def test_collection_rules_report_only_allowlisted_rule_facts(tmp_path: Path) -> None:
    env = os.environ | {
        "AZ_LOG": str(tmp_path / "az.log"),
        "ASSOCIATIONS": json.dumps(
            {
                "value": [
                    {
                        "properties": {
                            "dataCollectionRuleId": (
                                "/subscriptions/test/resourceGroups/rg/providers/"
                                "Microsoft.Insights/dataCollectionRules/insights"
                            )
                        }
                    },
                    {
                        "properties": {
                            "dataCollectionRuleId": (
                                "/subscriptions/test/resourceGroups/rg/providers/"
                                "Microsoft.Insights/dataCollectionRules/no-endpoint"
                            )
                        }
                    },
                    {
                        "properties": {
                            "dataCollectionRuleId": (
                                "/subscriptions/test/resourceGroups/rg/providers/"
                                "Microsoft.Insights/dataCollectionRules/unreadable"
                            )
                        }
                    },
                    {
                        "properties": {
                            "dataCollectionRuleId": (
                                "/subscriptions/test/resourceGroups/rg/providers/"
                                "Microsoft.Insights/dataCollectionRules/missing"
                            )
                        }
                    },
                    {
                        "properties": {
                            "dataCollectionRuleId": (
                                "/subscriptions/test;echo-secret/resourceGroups/rg/"
                                "providers/Microsoft.Insights/dataCollectionRules/invalid"
                            )
                        }
                    },
                ]
            }
        ),
    }
    script = r"""
source scripts/azure-ops.d/_tier_b_site.sh
az() {
  printf '%s\n' "$*" >>"$AZ_LOG"
  local url="$6"
  case "$url" in
    *dataCollectionRuleAssociations\?*)
      printf '%s\n' "$ASSOCIATIONS"
      ;;
    */dataCollectionRules/insights\?*)
      cat <<'JSON'
{"properties":{
  "dataSources":{"extensions":[{"streams":["Microsoft-Perf","Microsoft-InsightsMetrics"]}]},
  "dataCollectionEndpointId":"/subscriptions/test/resourceGroups/rg/providers/Microsoft.Insights/dataCollectionEndpoints/endpoint",
  "dataFlows":[{"transformKql":"where true"},{"transformKql":""}],
  "sensitiveSetting":"secret-canary"
}}
JSON
      ;;
    */dataCollectionRules/missing\?*)
      return 1
      ;;
    */dataCollectionRules/no-endpoint\?*)
      cat <<'JSON'
{"properties":{"dataSources":{"extensions":[{"streams":["Microsoft-Perf"]}]},"dataFlows":[]}}
JSON
      ;;
    */dataCollectionRules/unreadable\?*)
      printf '%s\n' 'not-json'
      ;;
    *)
      return 90
      ;;
  esac
}
tier_b_site_report_collection_rules \
  /subscriptions/test/resourceGroups/rg/providers/Microsoft.Kubernetes/connectedClusters/cluster
"""

    result = _shell(script, env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        "| insights | present | Microsoft-Perf Microsoft-InsightsMetrics | set | 1 |"
        in result.stdout
    )
    assert "| no-endpoint | present | Microsoft-Perf | none | 0 |" in result.stdout
    assert "| missing | absent | - | - | - |" in result.stdout
    assert "| unreadable | unreadable | - | - | - |" in result.stdout
    assert "secret-canary" not in result.stdout
    assert "echo-secret" not in result.stdout
    assert "where true" not in result.stdout
    calls = Path(env["AZ_LOG"]).read_text(encoding="utf-8").splitlines()
    assert len(calls) == 5
    assert all(call.startswith("rest --method get ") for call in calls)
    assert not any("dataCollectionRules/invalid" in call for call in calls)

    env["ASSOCIATIONS"] = json.dumps({"value": []})
    empty = _shell(script, env)

    assert empty.returncode == 0, empty.stderr + empty.stdout
    assert "| Collection rule | State | Streams | Endpoint | Transformed flows |" in empty.stdout
    assert "| insights |" not in empty.stdout


def test_monitoring_report_handles_failed_proxy_renewal(tmp_path: Path) -> None:
    env = os.environ | {
        "TIER_B_SITE_TEMP_DIR": str(tmp_path),
        "RENEW_LOG": str(tmp_path / "renew.log"),
    }
    script = r"""
source scripts/azure-ops.d/_tier_b_site.sh
cp_monitoring_state() { printf 'Azure monitoring facts\n'; }
tier_b_site_report_collection_rules() { printf 'Collection rule facts\n'; }
tier_b_site_renew_proxy() {
  printf 'renewed\n' >>"$RENEW_LOG"
  return 1
}
TIER_B_SITE_CLUSTER=aks-tbr1a2b3c
tier_b_site_report_monitoring
"""

    result = _shell(script, env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.splitlines() == [
        "Azure monitoring facts",
        "Collection rule facts",
        "Monitoring agent state: unavailable",
    ]
    assert Path(env["RENEW_LOG"]).read_text(encoding="utf-8").splitlines() == ["renewed"]
    assert not (tmp_path / "k3s-shim").exists()


def test_diagnostics_order_monitoring_and_restrict_shim_commands(
    tmp_path: Path,
) -> None:
    env = _environment(tmp_path)
    env["AZ_MONITOR_EXTENSION"] = json.dumps(
        {
            "properties": {
                "provisioningState": "Succeeded",
                "currentVersion": "3.9.1",
                "configurationSettings": {"workspace": "value-canary"},
                "statuses": [{"code": "Installed", "level": "Info"}],
            }
        }
    )
    env["AZ_ASSOCIATIONS"] = json.dumps(
        {
            "value": [
                {
                    "name": "ContainerInsights",
                    "properties": {
                        "dataCollectionRuleId": (
                            "/subscriptions/test/resourceGroups/rg/providers/"
                            "Microsoft.Insights/dataCollectionRules/insights"
                        )
                    },
                }
            ]
        }
    )
    env["AZ_RULE_RESPONSE"] = json.dumps(
        {
            "properties": {
                "dataSources": {"extensions": [{"streams": ["Microsoft-Perf"]}]},
                "dataCollectionEndpointId": "/subscriptions/test/endpoint",
                "dataFlows": [{"transformKql": "where true"}],
            }
        }
    )
    env["SHIM_LOG"] = str(tmp_path / "shim.log")
    env["MODEL_PODS"] = json.dumps([_model_pod("reasoning", restarts=1)])
    env["MODEL_LOGS"] = json.dumps({"reasoning": {"previous": "worker failed safely"}})

    az_path = tmp_path / "bin" / "az"
    az_source = az_path.read_text(encoding="utf-8")
    az_source = az_source.replace(
        'else:\n        extension = url.split("/extensionTypes/")[1].split("/")[0]',
        'elif "/extensions/azuremonitor-containers?" in url:\n'
        '        print(os.environ.get("AZ_MONITOR_EXTENSION", "{}"))\n'
        '    elif "/dataCollectionRuleAssociations?" in url:\n'
        '        print(os.environ.get("AZ_ASSOCIATIONS", "{}"))\n'
        '    elif "/dataCollectionRules/" in url:\n'
        '        print(os.environ.get("AZ_RULE_RESPONSE", "{}"))\n'
        "    else:\n"
        '        extension = url.split("/extensionTypes/")[1].split("/")[0]',
    )
    az_path.write_text(az_source, encoding="utf-8")

    kubectl_path = tmp_path / "bin" / "kubectl"
    kubectl_source = kubectl_path.read_text(encoding="utf-8")
    kubectl_source = kubectl_source.replace(
        "else:\n    raise SystemExit(90)",
        'elif args[:1] == ["--kubeconfig"] and args[3] in ("get", "top"):\n'
        '    print("")\n'
        "else:\n    raise SystemExit(90)",
    )
    kubectl_path.write_text(kubectl_source, encoding="utf-8")

    timeout = tmp_path / "bin" / "timeout"
    timeout.write_text(
        """#!/usr/bin/env python3
import os
import subprocess
import sys

args = sys.argv[1:]
if args[:1] == ["--kill-after"]:
    args = args[2:]
elif args and args[0].startswith("--kill-after="):
    args = args[1:]
if len(args) >= 3 and args[1] == "bash" and args[2].endswith("_site-node-monitoring.sh"):
    allowed = subprocess.run(["k3s", "kubectl", "get", "pods"], check=False).returncode
    rejected = subprocess.run(["k3s", "get", "pods"], check=False).returncode
    with open(os.environ["SHIM_LOG"], "w", encoding="utf-8") as log:
        log.write(f"allowed={allowed} rejected={rejected}\\n")
    os.execvp(args[1], args[1:])
os.execvp(args[1], args[1:])
""",
        encoding="utf-8",
    )
    timeout.chmod(0o755)
    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    output = result.stdout
    assert output.index("| Warning event (UTC) |") < output.index("| Monitoring |")
    assert output.index("| Monitoring |") < output.index("| Collection rule |")
    assert output.index("| Collection rule |") < output.index("Monitoring agent state:")
    assert output.index("Monitoring agent state:") < output.index(
        "| Model server log of model-serving/reasoning (masked) |"
    )
    assert "| worker failed safely |" in output
    assert "value-canary" not in output
    assert "Monitoring agent state:" in output
    assert Path(env["SHIM_LOG"]).read_text(encoding="utf-8").strip() == ("allowed=0 rejected=1")

    monitoring_calls = [call for call in _kubectl_calls(env) if "--kubeconfig" in call]
    assert monitoring_calls
    for call in monitoring_calls:
        assert call[0] == "--kubeconfig"
        assert call[2] == "--request-timeout=60s"
        assert call[3] in {"get", "top"}

    azure_calls = _calls(env)
    for call in azure_calls:
        assert (
            call[:2] == ["extension", "show"]
            or call[:3] == ["stack", "group", "show"]
            or call[:2] == ["connectedk8s", "show"]
            or call[:2] == ["connectedk8s", "proxy"]
            or call[:2] == ["k8s-extension", "list"]
            or call[:3] == ["k8s-configuration", "flux", "list"]
            or call[:3] == ["rest", "--method", "get"]
            or (
                call[:3] == ["rest", "--method", "post"]
                and call[call.index("--url") + 1].startswith("https://api.loganalytics.io/")
            )
        ), call
