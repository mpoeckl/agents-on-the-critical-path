#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-site-diagnostics <run>
# Reports why the Azure Local site is not compliant without changing it: the cluster's distribution, its extensions and the extension versions offered for it, the Flux objects that are not compliant and, through the cluster-connect proxy, the pods and Flux objects that are not ready, the latest warning events and the masked log lines of a model server that restarts or is not ready, the Container insights records that the platform workspace received from the cluster, the workspace's daily cap state and billable volume by data type, and the Azure and Kubernetes state of the Container insights agent.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

TIER_B_SITE_TEMP_DIR=""
# shellcheck disable=SC2034
TIER_B_SITE_PROXY_PID=""

# Prints the distribution facts of the connected cluster, its installed extensions and, for each
# extension type that the site pins, the newest versions offered for the cluster on the stable
# release train with the Kubernetes versions that each version lists as unsupported.
tier_b_site_diagnostics_extensions() {
  local facts installed extension_type api response rows=""
  facts="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>/dev/null || echo '{}')"
  jq -r '
    def clean: tostring | gsub("[\t\r\n|`]"; " ") | .[0:60];
    [(.kind // "-"), (.distribution // "-"), (.distributionVersion // "-"),
     (.infrastructure // "-"), (.kubernetesVersion // "-"), (.agentVersion // "-")]
    | map(clean) | @tsv
  ' <<<"$facts" 2>/dev/null |
    cp_table "Cluster kind" "Distribution" "Distribution version" "Infrastructure" \
      "Kubernetes version" "Agent version"
  installed="$(az k8s-extension list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null || echo '[]')"
  jq -r '
    def clean: tostring | gsub("[\t\r\n|`]"; " ") | .[0:60];
    .[]? | [(.name // "-"), (.extensionType // "-"), (.version // "-"),
      (.provisioningState // "-")] | map(clean) | @tsv
  ' <<<"$installed" 2>/dev/null |
    cp_table "Extension" "Type" "Version" "Provisioning state"
  for extension_type in microsoft.flux microsoft.policyinsights \
    microsoft.azuremonitor.containers microsoft.arcnetworking; do
    response=""
    for api in 2024-11-01-preview 2023-05-01-preview; do
      response="$(az rest --method get --only-show-errors -o json \
        --url "/subscriptions/{subscriptionId}/resourceGroups/${RG_SITE}/providers/Microsoft.Kubernetes/connectedClusters/${TIER_B_SITE_CLUSTER}/providers/Microsoft.KubernetesConfiguration/extensionTypes/${extension_type}/versions?api-version=${api}&releaseTrain=stable" \
        2>/dev/null)" && break
      response=""
    done
    if [ -z "$response" ]; then
      rows+="${extension_type}"$'\t'"not listed"$'\t'"-"$'\n'
      continue
    fi
    # Both response shapes: a list of versions with their unsupported Kubernetes versions, and
    # the older object with the versions of each release train.
    rows+="$(jq -r --arg extension "$extension_type" '
      def clean: tostring | gsub("[\t\r\n|`]"; " ") | .[0:200];
      ([(if type == "array" then . elif type == "object" then (.value // []) else [] end)[]?
          | {version: (.properties.version // .name // ""),
             unsupported: (.properties.unsupportedKubernetesVersions // null)}]
       + [(if type == "object" then (.versions // []) else [] end)[]?
          | select(((.releaseTrain // "") | ascii_downcase) == "stable")
          | (.versions // [])[] | {version: ., unsupported: null}])
      | map(select((.version | type) == "string"
          and (.version | test("^[0-9]+(\\.[0-9]+)+$"))))
      | unique_by(.version)
      | if length == 0 then [[$extension, "none listed", "-"]]
        else sort_by(.version | split(".") | map(tonumber)) | .[-6:]
          | map([$extension, .version,
              (if .unsupported == null then "-" else (.unsupported | tojson) end)])
        end
      | .[] | map(clean) | @tsv
    ' <<<"$response" 2>/dev/null || printf '%s\tunreadable\t-' "$extension_type")"$'\n'
  done
  printf '%s' "$rows" | awk 'NF' |
    cp_table "Extension type" "Version offered" "Unsupported Kubernetes versions"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-b-site-diagnostics <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 20 || return 1
  tier_b_site_install_extensions || return 1
  CP_RUN_ID="$1"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  # Used by the sourced cluster connectivity and diagnostics helpers.
  # shellcheck disable=SC2034
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  local state
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" != not-found ] || {
    echo "The Tier B site does not exist."
    return 1
  }
  printf 'Tier B site stack: %s\nStack state: %s\n' "$TIER_B_SITE_STACK" "$state"
  tier_b_site_diagnostics_extensions || true
  tier_b_site_report_flux_objects || true
  tier_b_site_report_workspace || true
  tier_b_site_report_workspace_capping || true
  if ! tier_b_site_cluster_connected; then
    echo "The connected cluster is not Connected; its workloads cannot be read."
    return 0
  fi
  TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TIER_B_SITE_TEMP_DIR"
  tier_b_site_report_cluster_state
  tier_b_site_report_monitoring
  tier_b_site_report_model_server_log
}

tier_b_site_diagnostics_run() {
  local status=0
  main "$@" || status=$?
  tier_b_site_stop_proxy || true
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || rm -rf -- "$TIER_B_SITE_TEMP_DIR"
  return "$status"
}

tier_b_site_diagnostics_run "$@" 2>&1 | cp_sanitise
