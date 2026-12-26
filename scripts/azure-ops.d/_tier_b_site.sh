#!/usr/bin/env bash
# Shared implementation for the nested Azure Local site commands.
# shellcheck shell=bash
# shellcheck source=scripts/azure-ops.d/_tier_b.sh
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

# shellcheck disable=SC2034
TIER_B_SITE_STACK=""
TIER_B_SITE_CLUSTER=""
TIER_B_SITE_IMAGE=""
TIER_B_SITE_TOKEN=""
TIER_B_SITE_FAILED_STEP="preconditions"
# shellcheck disable=SC2034
TIER_B_SITE_CONTINUATION=false
TIER_B_SITE_ROWS=""
TIER_B_SITE_FLUX_REPORTED=false
TIER_B_SITE_PROGRESS_OBSERVED=false
TIER_B_SITE_WAIT_STOP=""
TIER_B_SITE_WAIT_DESCRIPTION=""
TIER_B_SITE_WAIT_SUMMARY=""
TIER_B_SITE_WAIT_LAST_AT=""
TIER_B_SITE_WAIT_ELAPSED=""
TIER_B_SITE_STACK_APPLIED=false
TIER_B_SITE_STACK_DETAILS=""

tier_b_site_stack_name() {
  printf 'cp-tierb-site-%s\n' "$1"
}

tier_b_site_cluster_name() {
  printf 'aks-tb%s\n' "${1#r}"
}

tier_b_site_image_name() {
  printf 'sql-%s\n' "${1#r}"
}

tier_b_site_bom_version() {
  tier_b_site_bom_value "$1" version
}

tier_b_site_bom_value() {
  local name="$1" field="$2" root value
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  value="$(awk -v wanted="$name" -v field="$field" '
    /^  - name: / { in_entry = substr($0, 11) == wanted; next }
    in_entry && $0 ~ ("^    " field ": ") {
      sub("^    " field ": ", "")
      gsub(/^'\''|'\''$/, "")
      print
      exit
    }
  ' "$root/infra/bom.yaml")"
  [ -n "$value" ] || {
    printf 'The bill of materials has no %s for %s.\n' "$field" "$name"
    return 1
  }
  printf '%s\n' "$value"
}

tier_b_site_require_sql_image() {
  local region="$1" image response
  image="$(tier_b_site_bom_value \
    'SQL Server 2025 on Windows Server 2025, Enterprise Developer' source)" || return 1
  if response="$(CP_AZ_EXPECT_NOT_FOUND=true az vm image show --location "$region" --urn "$image" \
    -o json --only-show-errors 2>&1)"; then
    return 0
  elif cp_is_not_found "$response"; then
    printf 'The pinned SQL marketplace image is unavailable in %s.\n' "$region"
  else
    printf 'Could not read the pinned SQL marketplace image (code %s).\n' \
      "$(cp_az_error_code "$response")" >&2
  fi
  return 1
}

tier_b_site_load_platform() {
  tier_b_load_platform || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_PRIVATE_ENDPOINT_PREFIX="$(cp_stack_output cp-platform "$RG_PLATFORM" privateEndpointPrefix |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_SERVICE_BUS_HOST="$(cp_stack_output cp-platform "$RG_PLATFORM" serviceBusHost |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_QUEUE_IDS="$(cp_stack_output cp-platform "$RG_PLATFORM" queueIds |
    jq -ec 'select(type == "object" and length > 0)')" || return 1
  TIER_B_SITE_REGISTRY_LOGIN_SERVER="$(cp_stack_output cp-platform "$RG_PLATFORM" registryLoginServer |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_SITE_PULL_TOKEN_NAME="$(cp_stack_output cp-platform "$RG_PLATFORM" pullTokenName |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_KEY_VAULT_NAME="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultName |
    jq -er 'select(type == "string" and length > 0)')" || return 1
}

tier_b_site_require_deployed_host() {
  local summary result remaining status_script
  status_script="$(dirname "${BASH_SOURCE[0]}")/tier-b-status.sh"
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 1
  if ! summary="$(timeout "$remaining" bash "$status_script" "$CP_RUN_ID" 2>/dev/null)"; then
    echo "The Tier B run must report deployed; its status summary is unavailable."
    return 1
  fi
  result="$(tail -n 1 <<<"$summary")"
  [ "$result" = deployed ] || {
    [[ "$result" =~ ^(deployed|deploying|failed)$ ]] || result=unknown
    printf 'The Tier B run must report deployed; current status: %s\n' "$result"
    return 1
  }
}

tier_b_site_install_extensions() {
  cp_az_extension aksarc "$(tier_b_site_bom_version 'aksarc Azure CLI extension')" &&
    cp_az_extension connectedk8s "${CP_CONNECTEDK8S_EXTENSION_VERSION:-1.11.6}" &&
    cp_az_extension k8s-configuration "${CP_K8S_CONFIGURATION_EXTENSION_VERSION:-2.3.0}" &&
    cp_az_extension k8s-extension "$(tier_b_site_bom_version 'k8s-extension Azure CLI extension')" &&
    cp_az_extension connectedmachine \
      "$(tier_b_site_bom_version 'connectedmachine Azure CLI extension')"
}

tier_b_site_version_values() {
  jq -r '
    [.. | strings | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+([.-][A-Za-z0-9.-]+)?$"))]
    | unique | .[]
  '
}

# Prints the first non-empty line of standard input, shortened to 80 characters, with every
# character outside a small allowlist replaced by a question mark.
tier_b_site_first_line() {
  awk 'NF { print; exit }' | cut -c1-80 | sed -E 's|[^]A-Za-z0-9 ._:,;=(){}[/-]|?|g'
}

# Converts the standard output of a read-only Azure CLI command to one JSON document. The
# output may be a JSON document, a notice followed by a JSON document from a later line, or a
# Python literal of a dictionary or list. Fails without output when none of these is found.
tier_b_site_normalise_json() {
  python3 -c '
import ast
import json
import sys

lines = sys.stdin.read().splitlines()
starts = [0] + [i for i, line in enumerate(lines) if line.lstrip().startswith(("{", "["))]
for start in starts:
    candidate = "\n".join(lines[start:])
    for parse in (json.loads, ast.literal_eval):
        try:
            value = parse(candidate)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            continue
        if isinstance(value, (dict, list)):
            json.dump(value, sys.stdout)
            sys.exit(0)
sys.exit(1)
'
}

tier_b_site_json_only() {
  python3 -c '
import json
import sys

lines = sys.stdin.read().splitlines()
for start, line in enumerate(lines):
    if not line.lstrip().startswith(("{", "[")):
        continue
    try:
        value = json.loads("\n".join(lines[start:]))
    except (ValueError, TypeError, RecursionError):
        continue
    if isinstance(value, (dict, list)):
        json.dump(value, sys.stdout)
        sys.exit(0)
sys.exit(1)
'
}

# Runs a read-only Azure CLI command with standard error kept apart. Returns 0 with the JSON
# document in TIER_B_SITE_JSON, 2 with the raw output in TIER_B_SITE_TEXT when the output holds
# no JSON document, and 1 when the command fails, printing the first line of standard error,
# which TIER_B_SITE_ERROR keeps.
tier_b_site_json_read() {
  local strict_json=false quiet_unavailable=false
  local description error_file response normalised status=0
  while [[ "${1:-}" == --strict-json || "${1:-}" == --quiet-unavailable ]]; do
    case "$1" in
      --strict-json) strict_json=true ;;
      --quiet-unavailable) quiet_unavailable=true ;;
    esac
    shift
  done
  description="$1"
  shift
  TIER_B_SITE_JSON=""
  TIER_B_SITE_TEXT=""
  TIER_B_SITE_ERROR=""
  TIER_B_SITE_LISTING_UNAVAILABLE=false
  error_file="$(mktemp)"
  response="$("$@" 2>"$error_file")" || status=$?
  if (( status != 0 )); then
    if (( status == 75 )); then
      rm -f -- "$error_file"
      return 75
    fi
    if [ "$quiet_unavailable" = true ] && [ -s "$error_file" ]; then
      TIER_B_SITE_ERROR="$(head -n 1 "$error_file" | cut -c1-300)"
      if tier_b_site_listing_unavailable "$(<"$error_file")"; then
        TIER_B_SITE_LISTING_UNAVAILABLE=true
        rm -f -- "$error_file"
        return 1
      fi
    fi
    printf 'Could not read %s.\n' "$description"
    if [ -s "$error_file" ]; then
      TIER_B_SITE_ERROR="${TIER_B_SITE_ERROR:-$(head -n 1 "$error_file" | cut -c1-300)}"
      printf 'Azure CLI: %s\n' "$TIER_B_SITE_ERROR"
    fi
    rm -f -- "$error_file"
    return 1
  fi
  rm -f -- "$error_file"
  if [ "$strict_json" = true ]; then
    if normalised="$(tier_b_site_json_only <<<"$response")"; then
      TIER_B_SITE_JSON="$normalised"
      return 0
    fi
    printf 'The response for %s is not plain JSON.\n' "$description"
    return 1
  fi
  if normalised="$(tier_b_site_normalise_json <<<"$response")"; then
    if ! jq -e . >/dev/null 2>&1 <<<"$response"; then
      printf 'The response for %s was not plain JSON; its first line starts with: %s\n' \
        "$description" "$(tier_b_site_first_line <<<"$response")"
    fi
    TIER_B_SITE_JSON="$normalised"
    return 0
  fi
  printf 'The response for %s is not JSON; its first line starts with: %s\n' \
    "$description" "$(tier_b_site_first_line <<<"$response")"
  TIER_B_SITE_TEXT="$response"
  return 2
}

# Prints one line per Kubernetes patch version that the custom location offers, with the
# readiness of its Linux image: ready or not-ready. az aksarc get-versions lists the patch
# versions as the keys of patchVersions under properties.values; keys in snake case are
# accepted as well. Any other shape falls back to the version keys and strings of the
# response with unknown readiness.
tier_b_site_kubernetes_versions() {
  jq -r '
    def is_version: test("^[0-9]+\\.[0-9]+\\.[0-9]+$");
    def camel: if test("_") then gsub("_(?<c>[a-z])"; .c | ascii_upcase) else . end;
    walk(if type == "object" then with_entries(.key |= camel) else . end) as $document
    | [($document | if type == "array" then .[] else . end | .properties?.values? // empty)
      | .[]? | (.patchVersions? // {})
      | to_entries[] | select(.key | is_version)
      | (if any(.value.readiness[]?; .osType == "Linux" and .ready == true)
          then "ready" else "not-ready" end) as $state
      | "\(.key)\t\($state)"] as $documented
    | if ($documented | length) > 0 then $documented
      else [($document | .. | objects | keys[]), ($document | .. | strings)]
        | map(select(is_version) | "\(.)\tunknown") end
    | unique | .[]
  '
}

# Prints the version numbers of a response that holds no JSON document, with unknown readiness.
tier_b_site_kubernetes_text_versions() {
  grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | sort -u | awk '{ print $0 "\tunknown" }'
}

# Prints ready, not-ready, unknown or missing for one Kubernetes version in such a list.
tier_b_site_kubernetes_version_state() {
  local expected="$1" versions="$2"
  awk -F '\t' -v version="$expected" '
    $1 == version { state = $2 }
    END { print (state == "" ? "missing" : state) }
  ' <<<"$versions"
}

# Reads the Kubernetes versions that the custom location offers into
# TIER_B_SITE_KUBERNETES_VERSIONS, one version and readiness per line.
tier_b_site_read_kubernetes_versions() {
  local custom_location="$1" status=0
  TIER_B_SITE_KUBERNETES_VERSIONS=""
  AZURE_CORE_COLLECT_TELEMETRY=no AZURE_CORE_SURVEY_MESSAGE=no \
    tier_b_site_json_read --strict-json \
    "the Kubernetes versions offered by the custom location" \
    az aksarc get-versions --custom-location "$custom_location" \
    --resource-group "$RG_SITE" -o json --only-show-errors || status=$?
  case "$status" in
    0)
      TIER_B_SITE_KUBERNETES_VERSIONS="$(tier_b_site_kubernetes_versions <<<"$TIER_B_SITE_JSON")"
      ;;
    2)
      TIER_B_SITE_KUBERNETES_VERSIONS="$(tier_b_site_kubernetes_text_versions <<<"$TIER_B_SITE_TEXT")"
      ;;
    75) return 75 ;;
    *)
      return 1
      ;;
  esac
}

tier_b_site_kubernetes_version_ready() {
  local custom_location="$1" expected="$2"
  tier_b_site_read_kubernetes_versions "$custom_location" >/dev/null 2>&1 || return 1
  [ "$(tier_b_site_kubernetes_version_state "$expected" \
    "$TIER_B_SITE_KUBERNETES_VERSIONS")" = ready ]
}

tier_b_site_kubernetes_image_probe() {
  local custom_location="$1" expected="$2"
  tier_b_site_read_kubernetes_versions "$custom_location" >/dev/null 2>&1 || return 1
  if [ "$(tier_b_site_kubernetes_version_state "$expected" \
    "$TIER_B_SITE_KUBERNETES_VERSIONS")" = ready ]; then
    return 0
  fi
  jq -c '
    [.. | objects | (.patchVersions // .patch_versions // empty)
      | to_entries[] | .key as $version
      | .value.readiness[]? | [$version, (.osType // .os_type // ""),
        (.osSku // .os_sku // ""), (.ready // false)]]
    | sort
  ' <<<"$TIER_B_SITE_JSON"
  return 1
}

tier_b_site_require_version() {
  local component="$1" expected="$2" response="$3" available
  available="$(tier_b_site_version_values <<<"$response")"
  if ! grep -Fxq -- "$expected" <<<"$available"; then
    printf 'Pinned %s version %s is unavailable. Available versions:\n' "$component" "$expected"
    if [ -n "$available" ]; then
      printf '%s\n' "$available"
    else
      echo "none reported"
    fi
    return 1
  fi
}

# True when the last failed read was refused because the listing itself is not offered for
# the region or API version, rather than because of the caller or the request.
tier_b_site_listing_unavailable() {
  if [ "$#" -eq 0 ]; then
    [ "${TIER_B_SITE_LISTING_UNAVAILABLE:-false}" = true ]
    return
  fi
  local error="${1:-${TIER_B_SITE_ERROR:-}}" line rest matched candidate code=""
  while IFS= read -r line; do
    if [[ "$line" =~ ^[[:space:]]*ERROR:[[:space:]]*\(([A-Za-z][A-Za-z0-9_.-]{0,63})\) ]]; then
      candidate="${BASH_REMATCH[1]}"
      case "$candidate" in
        InvalidResourceType|NoRegisteredProviderFound|InvalidApiVersionParameter) ;;
        *) return 1 ;;
      esac
      if [ -n "$code" ] && [ "$code" != "$candidate" ]; then
        return 1
      fi
      code="$candidate"
    fi
    rest="$line"
    while [[ "$rest" =~ \"code\"[[:space:]]*:[[:space:]]*\"([A-Za-z][A-Za-z0-9_.-]{0,63})\" ]]; do
      candidate="${BASH_REMATCH[1]}"
      case "$candidate" in
        InvalidResourceType|NoRegisteredProviderFound|InvalidApiVersionParameter) ;;
        *) return 1 ;;
      esac
      if [ -n "$code" ] && [ "$code" != "$candidate" ]; then
        return 1
      fi
      code="$candidate"
      matched="${BASH_REMATCH[0]}"
      rest="${rest#*"$matched"}"
    done
  done <<<"$error"
  case "$code" in
    InvalidResourceType|NoRegisteredProviderFound|InvalidApiVersionParameter) return 0 ;;
    *) return 1 ;;
  esac
}

# Checks a pinned extension version against the published versions. When the listing is not
# offered, the check is reported as not possible and the site deployment validates the version.
tier_b_site_require_listed_version() {
  local component="$1" expected="$2" description="$3" status=0
  shift 3
  tier_b_site_json_read --quiet-unavailable "$description" "$@" || status=$?
  if (( status == 0 )); then
    tier_b_site_require_version "$component" "$expected" "$TIER_B_SITE_JSON"
    return
  fi
  if (( status == 1 )) && tier_b_site_listing_unavailable; then
    printf 'The %s versions cannot be listed here; the site deployment validates version %s.\n' \
      "$component" "$expected"
    return 0
  fi
  printf 'Available %s versions: none reported\n' "$component"
  return 1
}

tier_b_site_require_kubernetes_version() {
  local expected="$1" custom_location="$2" versions="$TIER_B_SITE_KUBERNETES_VERSIONS"
  case "$(tier_b_site_kubernetes_version_state "$expected" "$versions")" in
    ready|unknown)
      return 0
      ;;
    not-ready)
      # The Azure Local instance provisions the node images of the offered versions after its
      # deployment, so a new instance can offer the pinned version before its image is ready.
      printf 'Pinned Kubernetes version %s is offered, but its Linux image is not ready.\n' "$expected"
      cp_wait_progress "the Linux image of Kubernetes version $expected" \
        "${CP_KUBERNETES_IMAGE_STALL_SECONDS:-3600}" \
        tier_b_site_kubernetes_image_probe "$custom_location" "$expected"
      return
      ;;
  esac
  printf 'Pinned Kubernetes version %s is unavailable. Available versions:\n' "$expected"
  if [ -n "$versions" ]; then
    awk -F '\t' '{ print ($2 == "unknown" ? $1 : $1 " (" $2 ")") }' <<<"$versions"
  else
    echo "none reported"
  fi
  return 1
}

tier_b_site_check_versions() {
  local region="$1" custom_location="$2"
  local kubernetes arc_networking sql_extension status=0
  kubernetes="$(tier_b_site_bom_version 'AKS on Azure Local Kubernetes')" || return 1
  arc_networking="$(tier_b_site_bom_version 'Azure Arc networking extension')" || return 1
  sql_extension="$(tier_b_site_bom_version 'WindowsAgent.SqlServer extension')" || return 1

  tier_b_site_read_kubernetes_versions "$custom_location" || status=$?
  if (( status != 0 )); then
    (( status != 75 )) || return 75
    echo "Available Kubernetes versions: none reported"
    return 1
  fi
  tier_b_site_require_kubernetes_version "$kubernetes" "$custom_location" || return $?

  tier_b_site_require_listed_version "microsoft.arcnetworking" "$arc_networking" \
    "the published Azure Arc networking extension versions" \
    az k8s-extension extension-types list-versions-by-location \
    --location "$region" --extension-type microsoft.arcnetworking -o json \
    --only-show-errors || return 1

  tier_b_site_require_listed_version "WindowsAgent.SqlServer" "$sql_extension" \
    "the published WindowsAgent.SqlServer extension versions" \
    az connectedmachine extension image list --location "$region" \
    --publisher Microsoft.AzureData --extension-type WindowsAgent.SqlServer -o json \
    --only-show-errors
}

# Prints the versions of a cluster extension type that Azure offers for the Tier B cluster on
# the stable release train, one per line. The cluster-scoped listing filters by cluster type,
# Kubernetes version and region; the first API version that answers with versions is used.
# Returns 1 without output when no listing answers.
tier_b_site_cluster_extension_versions() {
  local extension_type="$1" cluster api response versions
  cluster="${TIER_B_SITE_CLUSTER:-$(tier_b_site_cluster_name "$CP_RUN_ID")}"
  for api in 2024-11-01-preview 2023-05-01-preview; do
    response="$(az rest --method get --only-show-errors -o json \
      --url "/subscriptions/{subscriptionId}/resourceGroups/${RG_SITE}/providers/Microsoft.Kubernetes/connectedClusters/${cluster}/providers/Microsoft.KubernetesConfiguration/extensionTypes/${extension_type}/versions?api-version=${api}&releaseTrain=stable" \
      2>/dev/null)" || continue
    versions="$(jq -r '
      [((if type == "array" then . else (.value // []) end)[]?
          | (.properties.version // .name // empty)),
       ((if type == "object" then (.versions // []) else [] end)[]?
          | select(((.releaseTrain // "") | ascii_downcase) == "stable")
          | (.versions // [])[])]
      | .[] | strings
    ' <<<"$response" 2>/dev/null |
      grep -E '^[0-9A-Za-z.+-]{1,40}$' |
      grep -E '^[0-9]+(\.[0-9]+)+([+-][0-9A-Za-z.-]+)?$' | sort -uV)" || versions=""
    if [ -n "$versions" ]; then
      printf '%s\n' "$versions"
      return 0
    fi
  done
  return 1
}

tier_b_site_policy_extension_absent() {
  local extensions
  extensions="$(az k8s-extension list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 2
  jq -e 'type == "array" and all(.[]; (.name | type) == "string")' \
    <<<"$extensions" >/dev/null 2>&1 || return 2
  jq -e 'all(.[]; (.name | ascii_downcase) != "azurepolicy")' \
    <<<"$extensions" >/dev/null 2>&1
}

tier_b_site_delete_policy_extension() {
  az k8s-extension delete --cluster-name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --cluster-type connectedClusters --name azurepolicy --yes --no-wait \
    --only-show-errors >/dev/null 2>&1 || return 1
  cp_wait "policy extension removal" 300 tier_b_site_policy_extension_absent
}

# Checks a pinned extension version against the versions Azure offers for the existing Tier B
# cluster before the stack is applied again. A listing that does not answer leaves the check to
# the deployment.
tier_b_site_require_cluster_extension_version() {
  local extension_type="$1" version="$2" offered
  if ! offered="$(tier_b_site_cluster_extension_versions "$extension_type")"; then
    printf 'The %s versions offered for the cluster cannot be listed; the deployment validates version %s.\n' \
      "$extension_type" "$version"
    return 0
  fi
  grep -qxF -- "$version" <<<"$offered" && return 0
  printf 'Pinned %s version %s is not offered for the cluster on the stable release train. Offered versions: %s\n' \
    "$extension_type" "$version" "$(tier_b_site_join_lines "$offered")"
  return 1
}

# Joins the non-empty lines of its argument with a comma and a space.
tier_b_site_join_lines() {
  local joined="" line
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    joined+="${joined:+, }${line}"
  done <<<"$1"
  printf '%s' "$joined"
}

# Succeeds when the deployment identity may create namespaces and secrets on the cluster. Azure
# RBAC role assignments on a connected cluster reach its authorisation webhook only after some
# minutes, and the cluster administrator assignment is created with the cluster.
tier_b_site_cluster_admin_ready() {
  local kubeconfig="$1"
  [ "$(KUBECONFIG="$kubeconfig" kubectl auth can-i create namespaces 2>/dev/null)" = yes ] &&
    [ "$(KUBECONFIG="$kubeconfig" kubectl auth can-i create secrets --all-namespaces \
      2>/dev/null)" = yes ]
}

tier_b_site_cluster_connected() {
  [ "$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query connectivityStatus -o tsv --only-show-errors 2>/dev/null || true)" = Connected ]
}

tier_b_site_flux_platform_settled() {
  local configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e '[.[] | select(.name == "platform")] |
    length == 1 and .[0].complianceState == "Compliant"' <<<"$configurations" >/dev/null
}

tier_b_site_flux_settled() {
  local configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e 'length > 0 and all(.[]; .complianceState == "Compliant")' \
    <<<"$configurations" >/dev/null
}

# Prints the Flux objects that are not compliant, from the JSON of the Flux configurations when
# given, else from a fresh listing of the site cluster.
tier_b_site_report_flux_objects() {
  local configurations="${1:-}" rows
  if [ -z "$configurations" ]; then
    configurations="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
      --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
      --only-show-errors 2>/dev/null)" || {
      echo "The Flux configurations of the site cluster could not be read."
      return 0
    }
  fi
  rows="$(tier_b_flux_object_rows <<<"$configurations" || true)"
  [ -n "$rows" ] || return 0
  printf '%s\n' "$rows" |
    cp_table "Flux configuration" "Object not compliant" "Compliance" "Condition"
}

# Prints tab-separated rows from a kubectl JSON list, by the first argument: pods that are not
# ready, Flux objects that are not ready, or the latest warning events; with "log", the
# error lines and the last lines of a plain text container log. Masks diagnostic messages as
# in scripts/azure-ops.d/_site-node-flux.sh and prints nothing for other input.
tier_b_site_cluster_rows() {
  python3 -c '
import json
import re
import sys

# Diagnostic masking matches scripts/azure-ops.d/_site-node-flux.sh.
MASKS = [
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}"), "<token>"),
    (re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"([0-9]{1,3}\.){3}[0-9]{1,3}"), "<ip>"),
    (re.compile(r"[A-Za-z0-9+/=_-]{48,}"), "<data>"),
]


def mask(text):
    text = " ".join(str(text).split())
    for pattern, replacement in MASKS[:-1]:
        text = pattern.sub(replacement, text)
    return MASKS[-1][0].sub(mask_data, text)


def mask_data(match):
    value = match.group()
    if re.fullmatch(
        r"[A-Za-z]+/[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?/"
        r"[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?", value
    ) and not any(MASKS[-1][0].search(part) for part in value.split("/")):
        return value
    return "<data>"


def clean(value, limit=300):
    text = re.sub(r"[\t\r\n|`]", " ", str(value))
    return re.sub(r" {2,}", " ", text).strip()[:limit] or "-"


def reason(value):
    if value is None or value == "":
        return "-"
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", value):
        return value
    return "withheld"


def moment(event):
    return (event.get("lastTimestamp") or event.get("eventTime")
            or (event.get("metadata") or {}).get("creationTimestamp") or "")


mode = sys.argv[1]
if mode == "log":
    # The first lines that report a failure, the first lines about the platform and memory, and
    # the last lines, in log order.
    lines = [line for line in sys.stdin.read().splitlines() if line.strip()]
    start = max(0, len(lines) - 40)
    failure = re.compile(r"(?i)(error|exception|traceback|died|killed|signal|illegal|"
                         r"unsupported|not supported|out of memory)")
    platform = re.compile(r"(?i)(warning|avx|amx|bf16|numa|cpu|memory)")
    first = [index for index in range(start) if failure.search(lines[index])][:25]
    first += [index for index in range(start)
              if platform.search(lines[index]) and not failure.search(lines[index])][:15]
    for index in sorted(set(first)) + list(range(start, len(lines))):
        print(clean(mask(lines[index]), 240))
    sys.exit(0)
try:
    items = json.load(sys.stdin).get("items") or []
except (ValueError, AttributeError):
    sys.exit(0)
if not isinstance(items, list):
    sys.exit(0)
items = [item for item in items if isinstance(item, dict)]
rows = []
if mode == "pods":
    for pod in items:
        metadata, status = pod.get("metadata") or {}, pod.get("status") or {}
        phase = status.get("phase") or "unknown"
        containers = status.get("containerStatuses") or []
        if phase == "Succeeded" or (phase == "Running" and containers
                                    and all(item.get("ready") for item in containers)):
            continue
        reasons, messages = [], []
        for item in (status.get("initContainerStatuses") or []) + containers:
            state = item.get("state") or {}
            waiting = state.get("waiting") or {}
            terminated = state.get("terminated") or {}
            detail = waiting or terminated
            if detail and (terminated or detail.get("reason") != "Completed"):
                last = (item.get("lastState") or {}).get("terminated") or {}
                suffix = ""
                if terminated:
                    suffix = " (exit {}, restarts {})".format(
                        terminated.get("exitCode", "-"), item.get("restartCount", 0))
                    if last:
                        suffix = suffix[:-1] + ", last reason {})".format(
                            reason(last.get("reason")))
                elif item.get("restartCount"):
                    suffix = " (restarts {}, last exit {} {})".format(
                        item.get("restartCount"), last.get("exitCode", "-"),
                        reason(last.get("reason")))
                reasons.append("{}: {}{}".format(
                    item.get("name") or "-", reason(detail.get("reason")), suffix))
            if waiting.get("message"):
                messages.append(mask(waiting["message"]))
        for condition in status.get("conditions") or []:
            if condition.get("status") != "True" and condition.get("message"):
                messages.append(mask(condition["message"]))
        rows.append(["{}/{}".format(metadata.get("namespace") or "-", metadata.get("name") or "-"),
                     phase, "; ".join(reasons) or reason(status.get("reason")),
                     "; ".join(messages) or mask(status.get("message") or "-")])
elif mode == "flux":
    for item in items:
        metadata = item.get("metadata") or {}
        if (item.get("spec") or {}).get("suspend"):
            continue
        conditions = (item.get("status") or {}).get("conditions") or []
        if not isinstance(conditions, list):
            conditions = []
        ready = next((condition for condition in conditions
                      if isinstance(condition, dict) and condition.get("type") == "Ready"), {})
        if ready.get("status") == "True":
            continue
        rows.append(["{} {}/{}".format(item.get("kind") or "-", metadata.get("namespace") or "-",
                                       metadata.get("name") or "-"),
                     "{} {}".format(ready.get("status") or "Unknown", reason(ready.get("reason"))),
                     mask(ready.get("message") or "-")])
elif mode == "events":
    for event in sorted(items, key=moment)[-20:]:
        target = event.get("involvedObject") or event.get("regarding") or {}
        rows.append([moment(event), "{} {}/{}".format(target.get("kind") or "-",
                                                      target.get("namespace") or "-",
                                                      target.get("name") or "-"),
                     reason(event.get("reason")), event.get("count") or 1,
                     mask(event.get("message") or event.get("note") or "-")])
for row in rows[:25]:
    print("\t".join(clean(value) for value in row))
' "$1"
}

# Prints the pods and Flux objects that are not ready and the latest warning events of the site
# cluster, read through the cluster-connect proxy; no container logs and no secret values.
tier_b_site_report_cluster_state() {
  local kubeconfig="${TIER_B_SITE_TEMP_DIR:-}/kubeconfig" listing
  [ -n "${TIER_B_SITE_TEMP_DIR:-}" ] || return 0
  # Reuses a running proxy, or starts one, which writes the kubeconfig.
  if ! tier_b_site_renew_proxy "$kubeconfig" "$TIER_B_SITE_TEMP_DIR/proxy.log" \
    >/dev/null 2>&1; then
    echo "The cluster state could not be read through the cluster-connect proxy."
    return 0
  fi
  listing="$(KUBECONFIG="$kubeconfig" kubectl get pods --all-namespaces -o json \
    --request-timeout=60s 2>/dev/null || true)"
  tier_b_site_cluster_rows pods <<<"$listing" |
    cp_table "Pod not ready" "Phase" "Reason" "Message"
  listing="$(KUBECONFIG="$kubeconfig" kubectl get \
    ocirepositories.source.toolkit.fluxcd.io,helmcharts.source.toolkit.fluxcd.io,kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io \
    --all-namespaces -o json --request-timeout=60s 2>/dev/null || true)"
  tier_b_site_cluster_rows flux <<<"$listing" |
    cp_table "Flux object not ready" "Ready" "Message"
  listing="$(KUBECONFIG="$kubeconfig" kubectl get events --all-namespaces \
    --field-selector type=Warning -o json --request-timeout=60s 2>/dev/null || true)"
  tier_b_site_cluster_rows events <<<"$listing" |
    cp_table "Warning event (UTC)" "Object" "Reason" "Count" "Message"
}

# Prints the masked failure, platform and last lines of the previous log of each model server container
# in model-serving that restarted or is not ready. The model server pods mount only the model
# weights and scratch volumes and no service account token, so the model server receives no
# credentials; it is the only container whose log a command prints.
# Prints, for each data collection rule associated with the cluster, whether the rule exists,
# the streams of its extension data source, whether it names a data collection endpoint and the
# number of its data flows with a transformation. Rule contents are not printed.
tier_b_site_report_collection_rules() {
  local cluster_id="$1" rules rule state
  [[ "$cluster_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || return 1
  rules="$(az rest --method get --only-show-errors \
    --url "${cluster_id}/providers/Microsoft.Insights/dataCollectionRuleAssociations?api-version=2024-03-11" \
    -o json 2>/dev/null | jq -r '.value[]?.properties.dataCollectionRuleId // empty' 2>/dev/null)" ||
    return 1
  while IFS= read -r rule; do
    [[ "$rule" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || continue
    if state="$(az rest --method get --only-show-errors \
      --url "${rule}?api-version=2024-03-11" -o json 2>/dev/null)"; then
      jq -r --arg name "${rule##*/}" '
        def clean: tostring | gsub("[^A-Za-z0-9 ._,:-]"; " ") | .[0:160];
        [$name, "present",
          ([.properties.dataSources.extensions[]?.streams[]?] | join(" ") | if . == "" then "none" else . end),
          (if (.properties.dataCollectionEndpointId // "") == "" then "none" else "set" end),
          ([.properties.dataFlows[]? | select((.transformKql // "") != "")] | length | tostring)]
        | map(clean) | @tsv
      ' <<<"$state" 2>/dev/null || printf '%s\tunreadable\t-\t-\t-\n' "${rule##*/}"
    else
      printf '%s\tabsent\t-\t-\t-\n' "${rule##*/}"
    fi
  done <<<"$rules" | { grep -E $'^[A-Za-z0-9._-]{1,64}\t' || true; } |
    cp_table "Collection rule" "State" "Streams" "Endpoint" "Transformed flows"
}

# Prints the Container insights setup of the site cluster: the Azure side with
# cp_monitoring_state and, through the cluster-connect proxy, the Kubernetes state of the agent
# with the fixed, masked script that a cloud site runs on its node (_site-node-monitoring.sh). A
# private shim maps the script's k3s kubectl calls to kubectl with the proxy's kubeconfig. The
# script prints no log line or configuration value.
tier_b_site_report_monitoring() {
  local cluster_id kubeconfig="${TIER_B_SITE_TEMP_DIR:-}/kubeconfig" shim
  cluster_id="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query id -o tsv --only-show-errors 2>/dev/null)" || cluster_id=""
  cp_monitoring_state "$cluster_id" || echo "Monitoring state: unavailable"
  tier_b_site_report_collection_rules "$cluster_id" || echo "Collection rules: unavailable"
  [ -n "${TIER_B_SITE_TEMP_DIR:-}" ] || return 0
  if ! tier_b_site_renew_proxy "$kubeconfig" "$TIER_B_SITE_TEMP_DIR/proxy.log" \
    >/dev/null 2>&1; then
    echo "Monitoring agent state: unavailable"
    return 0
  fi
  shim="$TIER_B_SITE_TEMP_DIR/k3s-shim"
  mkdir -p "$shim" && chmod 700 "$shim" || return 0
  cat >"$shim/k3s" <<'SHIM'
#!/usr/bin/env bash
[ "${1:-}" = kubectl ] || exit 1
shift
exec kubectl --kubeconfig "$TIER_B_SITE_MONITORING_KUBECONFIG" --request-timeout=60s "$@"
SHIM
  chmod 700 "$shim/k3s"
  echo "Monitoring agent state:"
  TIER_B_SITE_MONITORING_KUBECONFIG="$kubeconfig" PATH="$shim:$PATH" timeout 300 \
    bash "$(dirname "${BASH_SOURCE[0]}")/_site-node-monitoring.sh" 2>/dev/null || true
}

tier_b_site_report_model_server_log() {
  local kubeconfig="${TIER_B_SITE_TEMP_DIR:-}/kubeconfig" pods pod log
  [ -n "${TIER_B_SITE_TEMP_DIR:-}" ] || return 0
  pods="$(KUBECONFIG="$kubeconfig" kubectl -n model-serving get pods -o json \
    --request-timeout=60s 2>/dev/null | jq -r '
      .items[]? | select(any(.status.containerStatuses[]?; .name == "vllm"
        and (.ready != true or (.restartCount // 0) > 0))) | .metadata.name
    ' 2>/dev/null || true)"
  [ -n "$pods" ] || return 0
  while IFS= read -r pod; do
    [[ "$pod" =~ ^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$ ]] || continue
    log="$(KUBECONFIG="$kubeconfig" kubectl -n model-serving logs "$pod" -c vllm --previous \
      --tail=2000 --request-timeout=60s 2>/dev/null ||
      KUBECONFIG="$kubeconfig" kubectl -n model-serving logs "$pod" -c vllm \
        --tail=2000 --request-timeout=60s 2>/dev/null || true)"
    tier_b_site_cluster_rows log <<<"$log" |
      cp_table "Model server log of model-serving/${pod} (masked)"
  done <<<"$pods"
}

# Prints validated result rows from the JSON result lines of a Tier A test run on standard input:
# one row per check with its outcome and code, then the summary counts. Fails until the summary
# has arrived and matches the checks; other lines are ignored and never printed.
tier_b_site_test_rows_from_lines() {
  local run="$1"
  jq -R 'fromjson? | select(type == "object")' | jq -ser --arg run "$run" '
    [.[] | select(.run == $run)] as $records
    | [$records[] | select(has("check"))] as $checks
    | [$records[] | select(.summary == "tier-a-tests")] as $summaries
    | select(($summaries | length) == 1)
    | select($checks | all(
        (.check | type == "string" and test("^[a-z0-9-]+$")) and
        (.outcome == "passed" or .outcome == "failed") and
        (.code == null or (.code | type == "string" and test("^[a-z0-9-]+$")))))
    | select($summaries[0].passed == ([$checks[] | select(.outcome == "passed")] | length)
        and $summaries[0].failed == ([$checks[] | select(.outcome == "failed")] | length))
    | ($checks[] | [.check, .outcome, (.code // "-")] | @tsv),
      (["summary", "passed \($summaries[0].passed)", "failed \($summaries[0].failed)"] | @tsv)
  '
}

# Prints the content-free results of the Tier A test job of a run on the site: from the result
# lines of the job's log, read through the cluster-connect proxy while the job exists, otherwise
# from the platform workspace, as ./deploy.sh tier-a-test reads them for a cloud site. Only validated
# check names, outcomes, codes and counts are printed.
tier_b_site_test_result_rows() {
  local run="$1" kubeconfig="${TIER_B_SITE_TEMP_DIR:-}/kubeconfig" lines query response
  [[ "$run" =~ ^t[0-9a-f]{6}$ ]] || return 1
  if [ -n "${TIER_B_SITE_TEMP_DIR:-}" ] && [ -f "$kubeconfig" ] &&
    lines="$(KUBECONFIG="$kubeconfig" kubectl -n tier-a-tests logs "job/tier-a-tests-${run}" \
      -c checks --tail=2000 --request-timeout=60s 2>/dev/null)" &&
    tier_b_site_test_rows_from_lines "$run" <<<"$lines"; then
    return 0
  fi
  query="ContainerLogV2
| where PodNamespace == 'tier-a-tests'
| where PodName startswith 'tier-a-tests-${run}-'
| extend Line = tostring(LogMessage)
| where Line has '${run}'
| order by TimeGenerated asc
| project Line"
  response="$(tier_b_site_workspace_query "$query")" || return 1
  jq -r '.tables[]?.rows[]? | .[0] | strings' <<<"$response" |
    tier_b_site_test_rows_from_lines "$run"
}

# Runs a query over the last day in the platform workspace and prints the response.
tier_b_site_workspace_query() {
  local query="$1" customer_id body response status=0
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId |
    jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))')" || return 1
  body="$(mktemp)" || return 1
  chmod 600 "$body"
  if jq -cn --arg query "$query" '{query:$query,timespan:"P1D"}' >"$body"; then
    response="$(az rest --method post \
      --url "https://api.loganalytics.io/v1/workspaces/${customer_id}/query" \
      --resource https://api.loganalytics.io --body "@$body" \
      -o json --only-show-errors 2>/dev/null)" || status=1
  else
    status=1
  fi
  rm -f -- "$body"
  [ "$status" -eq 0 ] || return 1
  printf '%s\n' "$response"
}

# Prints the records that the monitoring tables of the platform workspace received from
# the site's connected cluster over the last two hours, by table with the newest time, and the
# records of all clusters, without content.
tier_b_site_report_workspace() {
  local cluster_id query response
  cluster_id="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query id -o tsv --only-show-errors 2>/dev/null)" || {
    echo "Workspace records: unavailable"
    return 0
  }
  [[ "$cluster_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || {
    echo "Workspace records: unavailable"
    return 0
  }
  query="let cluster = tolower('${cluster_id}');
let since = ago(2h);
let tables = union isfuzzy=true withsource=SourceTable
  KubePodInventory, KubeNodeInventory, KubeEvents, InsightsMetrics, ContainerLogV2, ArcK8sAuditAdmin;
union isfuzzy=true
  (tables
    | where TimeGenerated > since
    | summarize Records = count() by SourceTable
    | project Source = 'Table, all clusters', Item = SourceTable, Value = strcat(Records, ' records')),
  (tables
    | where TimeGenerated > since and tolower(_ResourceId) == cluster
    | summarize Records = count(), Newest = max(TimeGenerated) by SourceTable
    | project Source = 'Table, this cluster', Item = SourceTable,
        Value = strcat(Records, ' records, newest ', format_datetime(Newest, 'yyyy-MM-dd HH:mm')))
| order by Source asc, Item asc"
  response="$(tier_b_site_workspace_query "$query")" || {
    echo "Workspace records: unavailable"
    return 0
  }
  jq -r '.tables[0].rows[]? | select(length == 3) | map(tostring) | @tsv' <<<"$response" |
    { grep -E $'^(Table, all clusters|Table, this cluster)\t[A-Za-z0-9]{1,40}\t[A-Za-z0-9 :,-]{1,60}$' || true; } |
    cp_table "Workspace, last two hours" "Table" "Records"
  # The records of the cluster per hour over the last day show when ingestion stopped and
  # resumed, for comparison with the restarts of the monitoring agent.
  query="let cluster = tolower('${cluster_id}');
union isfuzzy=true KubePodInventory, KubeNodeInventory, KubeEvents, InsightsMetrics, ContainerLogV2, ArcK8sAuditAdmin
| where TimeGenerated > ago(24h) and tolower(_ResourceId) == cluster
| summarize Records = count(), Newest = max(TimeGenerated) by Hour = bin(TimeGenerated, 1h)
| order by Hour asc
| project Hour = format_datetime(Hour, 'yyyy-MM-dd HH:mm'),
    Value = strcat(Records, ' records, newest ', format_datetime(Newest, 'HH:mm'))"
  response="$(tier_b_site_workspace_query "$query")" || {
    echo "Workspace records per hour: unavailable"
    return 0
  }
  jq -r '.tables[0].rows[]? | select(length == 2) | map(tostring) | @tsv' <<<"$response" |
    { grep -E $'^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}\t[0-9]{1,12} records, newest [0-9]{2}:[0-9]{2}$' ||
      true; } |
    cp_table "Hour (UTC), this cluster, last day" "Records"
}

# Prints the daily ingestion cap of the platform workspace with its ingestion status and next
# reset, and the billable volume of the last 24 hours by data type, so that a stop of every
# record can be told apart from a collection fault. It prints no record content.
tier_b_site_report_workspace_capping() {
  local workspace_id capping row query response
  workspace_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId 2>/dev/null |
    jq -er 'select(type == "string" and test("^/subscriptions/[A-Za-z0-9/._()-]+$"))')" || {
    echo "Workspace daily cap: unavailable"
    return 0
  }
  capping="$(az resource show --ids "$workspace_id" --api-version 2025-07-01 \
    --query properties.workspaceCapping -o json --only-show-errors 2>/dev/null)" || capping=""
  row="$(jq -r '
    def clean: tostring | gsub("[^A-Za-z0-9 .:+-]"; " ") | .[0:40];
    select(type == "object" and length > 0)
    | [(.dailyQuotaGb // "-" | clean), (.dataIngestionStatus // "-" | clean),
       (.quotaNextResetTime // "-" | clean)] | @tsv
  ' <<<"$capping" 2>/dev/null)" || row=""
  if [ -n "$row" ]; then
    printf '%s\n' "$row" |
      cp_table "Workspace daily cap (GB)" "Ingestion status" "Next reset (UTC)"
  else
    echo "Workspace daily cap: unavailable"
  fi
  query="Usage
| where TimeGenerated > ago(24h) and IsBillable == true
| summarize MB = round(sum(Quantity), 1) by DataType
| top 10 by MB desc
| project Item = DataType, Value = strcat(MB, ' MB')"
  response="$(tier_b_site_workspace_query "$query")" || {
    echo "Workspace billable volume: unavailable"
    return 0
  }
  jq -r '.tables[0].rows[]? | select(length == 2) | map(tostring) | @tsv' <<<"$response" |
    { grep -E $'^[A-Za-z0-9_]{1,60}\t[0-9.]{1,12} MB$' || true; } |
    cp_table "Billable data type, last 24 hours" "Volume"
}

tier_b_site_connect_cluster() {
  local kubeconfig="$TIER_B_SITE_TEMP_DIR/kubeconfig"
  local proxy_log="$TIER_B_SITE_TEMP_DIR/proxy.log"
  if [ -z "${TIER_B_SITE_PROXY_PID:-}" ] || ! kill -0 "$TIER_B_SITE_PROXY_PID" 2>/dev/null; then
    tier_b_site_start_proxy "$kubeconfig" "$proxy_log" || return 1
  fi
  cp_wait "cluster-connect proxy" 120 tier_b_site_proxy_ready "$kubeconfig"
}

# Deployment stacks pass through several transient states (for example initializing,
# validating, waiting, deploying, updatingdenyassignments, deletingresources and canceling);
# only the states below are final. An empty state (unknown) is treated as final so that a
# wait reports it instead of waiting until the deadline.
tier_b_site_stack_state_final() {
  case "$1" in
    succeeded|failed|canceled|not-found|unknown) return 0 ;;
    *) return 1 ;;
  esac
}

tier_b_site_stack_finished() {
  local state
  state="$(tier_b_site_stack_wait_state)" || return 1
  tier_b_site_stack_state_final "$state"
}

tier_b_site_stack_wait_state() {
  local state error_file error
  error_file="$(mktemp)" || return 1
  if state="$(CP_AZ_EXPECT_NOT_FOUND=true az stack group show \
    --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query provisioningState -o tsv --only-show-errors 2>"$error_file")"; then
    rm -f -- "$error_file"
  else
    error="$(<"$error_file")"
    rm -f -- "$error_file"
    if cp_is_not_found "$error"; then
      echo not-found
      return 0
    fi
    return 1
  fi
  [[ "$state" =~ ^[A-Za-z][A-Za-z0-9_-]*$ ]] || return 1
  printf '%s\n' "${state,,}"
}

tier_b_site_stack_succeeded() {
  [ "$(tier_b_site_stack_wait_state)" = succeeded ]
}

# Captures operation metadata without messages, including nested deployments.
tier_b_site_stack_operations() {
  local group="$1" deployment="$2" depth="${3:-0}" json nested_group nested_name
  (( depth < 4 )) || return 0
  json="$(az deployment operation group list --resource-group "$group" --name "$deployment" \
    -o json --only-show-errors 2>/dev/null)" || return 1
  jq -ce --arg group "$group" --arg deployment "$deployment" '
    if type == "array" then . else error("invalid operations") end |
    [.[] | .properties as $p | {
      key: ([$group, $deployment, (.operationId // .id // ""),
        ($p.targetResource.id // "")] | tojson),
      state: ($p.provisioningState // ""),
      type: ($p.targetResource.resourceType // "-"),
      name: (($p.targetResource.resourceName // "-") | split("/") | last),
      startTime: ($p.startTime // ""),
      timestamp: ($p.timestamp // ""),
      duration: ($p.duration // ""),
      code: ($p.statusCode // "-")
    }] | sort_by(.key)' <<<"$json" || return 1
  while IFS=$'\t' read -r nested_group nested_name; do
    [ -n "$nested_name" ] || continue
    tier_b_site_stack_operations "$nested_group" "$nested_name" "$((depth + 1))" || return 1
  done < <(jq -r '.[] | select(.properties.targetResource.resourceType ==
    "Microsoft.Resources/deployments") | (.properties.targetResource.id // "") | split("/") |
    select(length >= 9) | [.[4], .[8]] | @tsv' <<<"$json")
}

tier_b_site_stack_progress() {
  local state deployment_id operations
  state="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query provisioningState -o tsv --only-show-errors 2>/dev/null)" || return 1
  [[ "$state" =~ ^[A-Za-z][A-Za-z0-9_-]*$ ]] || return 1
  deployment_id="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query deploymentId -o tsv --only-show-errors 2>/dev/null)" || return 1
  if [[ "$deployment_id" =~ ^/subscriptions/[^/]+/resourceGroups/([^/]+)/providers/Microsoft\.Resources/deployments/([^/]+)$ ]]; then
    operations="$(tier_b_site_stack_operations "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}")" ||
      return 1
  else
    operations=""
  fi
  printf '%s\n%s\n' "${state,,}" "$operations"
}

# Tracks operation age separately from the stable progress snapshot.
tier_b_site_stack_observe() {
  python3 - "$1" "${TIER_B_SITE_STACK_DETAILS:-}" "$SECONDS" "$2" <<'PY'
import datetime
import json
import re
import sys

snapshot, previous, clock, now = sys.argv[1:]
previous = json.loads(previous) if previous else {}
seen = previous.get("seen", {})
clock, now = int(clock), int(now)
operations = [op for line in snapshot.splitlines()[1:] if line
              for op in json.loads(line)]
final = {"succeeded", "failed", "canceled", "cancelled", "deleted", "completed", "skipped"}
running, rows, stable = [], [], []
duration_pattern = re.compile(
    r"^P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?"
    r"(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?$"
)


def clean(value):
    text = re.sub(r"[\s|`]+", " ", str(value)).strip()
    for pattern, replacement in [
        (r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}", "<token>"),
        (r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", "<id>"),
        (r"([0-9]{1,3}\.){3}[0-9]{1,3}", "<ip>"),
        (r"[A-Za-z0-9+/=_-]{48,}", "<data>"),
    ]:
        text = re.sub(pattern, replacement, text)
    return text[:160] or "-"


for op in operations:
    key, state = op["key"], op["state"]
    stable.append([key, state])
    active = bool(state) and state.lower() not in final
    age = max(0, clock - seen.setdefault(key, clock))
    operation_start = None
    if op["startTime"]:
        try:
            operation_start = datetime.datetime.fromisoformat(
                op["startTime"].replace("Z", "+00:00")
            ).timestamp()
        except (ValueError, TypeError, AttributeError, OverflowError):
            pass
    if operation_start is None and op["timestamp"]:
        try:
            timestamp = datetime.datetime.fromisoformat(
                op["timestamp"].replace("Z", "+00:00")
            ).timestamp()
            duration_match = duration_pattern.fullmatch(op["duration"])
            if duration_match and any(duration_match.groups()):
                parts = [float(part or 0) for part in duration_match.groups()]
                operation_start = timestamp - (
                    parts[0] * 86400 + parts[1] * 3600 + parts[2] * 60 + parts[3]
                )
        except (ValueError, TypeError, AttributeError, OverflowError):
            pass
    if operation_start is not None:
        age = max(age, max(0, int(now - operation_start)))
    duration = f"{age}s" if active else clean(op["duration"] or "-")
    fields = [clean(op["type"]), clean(op["name"]), clean(state), duration, clean(op["code"])]
    if active:
        running.append(" ".join(fields[:4]))
    if active or state.lower() in {"failed", "canceled", "cancelled"}:
        rows.append("\t".join(fields))

print(json.dumps({"seen": seen, "snapshot": stable, "active": bool(running),
                  "running": "; ".join(running[:5]),
                  "rows": "\n".join(rows)}))
PY
}

tier_b_site_report_stack_operations() {
  jq -r '.rows' <<<"$TIER_B_SITE_STACK_DETAILS" |
    cp_table "Resource type" "Name" "Provisioning state" "Duration" "Status code"
}

tier_b_site_cluster_progress() {
  local json
  json="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>/dev/null)" || return 1
  jq -ce 'select(type == "object") |
    [(.connectivityStatus // .properties.connectivityStatus // ""),
     (.provisioningState // .properties.provisioningState // ""),
     ([ (.conditions // .properties.conditions // [])[]? | [.type, .status, .reason] ] | sort)]' \
    <<<"$json" 2>/dev/null
}

tier_b_site_sql_progress() {
  local vm arc
  vm="$(az resource show --ids "$TIER_B_SITE_SQL_VM_ID" --api-version 2024-01-01 \
    -o json --only-show-errors 2>/dev/null)" || return 1
  arc="$(az connectedmachine show --name "$TIER_B_SITE_SQL_VM_NAME" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>/dev/null)" || return 1
  jq -cn --argjson vm "$vm" --argjson arc "$arc" '
    select(($vm | type) == "object" and ($arc | type) == "object") |
    [($vm.properties.provisioningState // ""), ($vm.properties.status.powerState //
      $vm.properties.powerState // $vm.properties.powerStateDisplayStatus // ""),
     ($arc.status // $arc.properties.status // ""),
     ($arc.provisioningState // $arc.properties.provisioningState // ""),
     ([ ($arc.conditions // $arc.properties.conditions // [])[]? | [.type, .status, .reason] ] | sort)]' \
    2>/dev/null
}

tier_b_site_flux_progress() {
  local configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -ce --arg scope "$1" 'select(type == "array") |
    [ .[] | select($scope == "all" or .name == "platform") |
      [.name, .provisioningState, .complianceState,
       ([ (.statuses // [])[] | [.kind, .namespace, .name, .complianceState,
         ([ (.statusConditions // [])[] | [.type, .status, .reason] ] | sort)] ] | sort)] ] | sort' \
    <<<"$configurations" 2>/dev/null
}

tier_b_site_progress_summary() {
  local source="$1" snapshot="$2" state count
  case "$source" in
    tier_b_site_stack_progress)
      state="${snapshot%%$'\n'*}"
      case "$state" in
        accepted|initializing|validating|waiting|deploying|creating|updating|running|inprogress|\
        provisioning|updatingdenyassignments|deletingresources|canceling|deleting|succeeded|\
        failed|canceled) ;;
        *) state=unknown ;;
      esac
      count="$(tail -n +2 <<<"$snapshot" | jq -s 'add // [] | length' 2>/dev/null)" || count=0
      printf 'stack state %s, %s operations' "$state" "$count"
      ;;
    tier_b_site_cluster_progress)
      state="$(jq -r '.[0] // ""' <<<"$snapshot" 2>/dev/null)" || state=""
      case "$state" in Connected|Connecting|Disconnected|Offline) ;; *) state=unknown ;; esac
      printf 'cluster connectivity %s' "$state"
      ;;
    tier_b_site_sql_progress)
      state="$(jq -r '.[2] // ""' <<<"$snapshot" 2>/dev/null)" || state=""
      case "$state" in Connected|Connecting|Disconnected|Offline) ;; *) state=unknown ;; esac
      printf 'SQL Arc connectivity %s' "$state"
      ;;
    tier_b_site_flux_progress)
      count="$(jq -r 'length as $total | "\(map(select(.[2] == "Compliant")) | length)/\($total)"' \
        <<<"$snapshot" 2>/dev/null)" || count=unknown
      printf 'Flux configurations compliant %s' "$count"
      ;;
    *) printf 'state observed' ;;
  esac
}

tier_b_site_progress_terminal() {
  local source="$1" snapshot="$2"
  case "$source" in
    tier_b_site_cluster_progress) jq -e '.[1] | ascii_downcase | . == "failed" or . == "canceled" or . == "cancelled"' <<<"$snapshot" >/dev/null 2>&1 ;;
    tier_b_site_sql_progress) jq -e '[.[0], .[3]] | any(.[]; ascii_downcase | . == "failed" or . == "canceled" or . == "cancelled")' <<<"$snapshot" >/dev/null 2>&1 ;;
    tier_b_site_flux_progress) jq -e 'any(.[]; (.[1] // "" | ascii_downcase) as $s | $s == "failed" or $s == "canceled" or $s == "cancelled")' <<<"$snapshot" >/dev/null 2>&1 ;;
    *) return 1 ;;
  esac
}

tier_b_site_wait_progress() {
  local description="$1" ready="$2" snapshot="$3" scope="${4:-}"
  local started="$SECONDS" last_at="$SECONDS" last="" current remaining delay summary="unavailable"
  local stall="${CP_STALL_SECONDS:-1200}"
  local epoch=0 running=""
  local finished=false active=false observed
  local CP_AZ_WAIT_DEADLINE
  local interval="${CP_WAIT_INTERVAL:-15}" next_notice=$((SECONDS + 60))
  [[ "$stall" =~ ^[0-9]+$ ]] && (( stall > 0 )) || stall=1200
  if [ "$snapshot" = tier_b_site_stack_progress ]; then
    TIER_B_SITE_STACK_DETAILS=""
    epoch="$(date +%s)"
  fi
  TIER_B_SITE_WAIT_STOP=""
  TIER_B_SITE_WAIT_DESCRIPTION="$description"
  TIER_B_SITE_WAIT_SUMMARY=""
  TIER_B_SITE_WAIT_LAST_AT=""
  TIER_B_SITE_WAIT_ELAPSED=""
  TIER_B_SITE_PROGRESS_OBSERVED=false
  while true; do
    CP_AZ_WAIT_DEADLINE=$((last_at + stall + 1))
    if "$ready" >/dev/null 2>&1; then
      if [ "$snapshot" != tier_b_site_stack_progress ] || tier_b_site_stack_succeeded; then
        [ -z "$last" ] || TIER_B_SITE_PROGRESS_OBSERVED=true
        return 0
      fi
      finished=true
    fi
    if current="$("$snapshot" "$scope" 2>/dev/null)" && [ -n "$current" ]; then
      summary="$(tier_b_site_progress_summary "$snapshot" "$current")"
      active=false
      if [ "$snapshot" = tier_b_site_stack_progress ]; then
        observed="$(tier_b_site_stack_observe "$current" \
          "$((epoch + SECONDS - started))")" || return 1
        TIER_B_SITE_STACK_DETAILS="$observed"
        active="$(jq -r '.active' <<<"$observed")"
        running="$(jq -r '.running' <<<"$observed")"
        current="${current%%$'\n'*}"$'\n'"$(jq -c '.snapshot' <<<"$observed")"
      fi
      if tier_b_site_progress_terminal "$snapshot" "$current"; then
        TIER_B_SITE_WAIT_STOP=terminal
        TIER_B_SITE_WAIT_SUMMARY="$summary"
        TIER_B_SITE_WAIT_LAST_AT="$last_at"
        TIER_B_SITE_WAIT_ELAPSED="$((SECONDS - started))"
        printf '%s failed: %s.\n' "$description" "$summary"
        return 1
      fi
      if [ -z "$last" ]; then
        last="$current"
      elif [ "$current" != "$last" ]; then
        last="$current"
        last_at="$SECONDS"
        TIER_B_SITE_PROGRESS_OBSERVED=true
      fi
      if [ "$active" = true ]; then
        last_at="$SECONDS"
        TIER_B_SITE_PROGRESS_OBSERVED=true
      fi
    fi
    if [ "$finished" = true ]; then
      TIER_B_SITE_WAIT_STOP=terminal
      TIER_B_SITE_WAIT_SUMMARY="$summary"
      TIER_B_SITE_WAIT_LAST_AT="$last_at"
      TIER_B_SITE_WAIT_ELAPSED="$((SECONDS - started))"
      printf '%s stopped: %s; %s.\n' "$description" "$TIER_B_SITE_WAIT_STOP" "$summary"
      tier_b_site_report_stack_operations
      # A completed failed stack still goes through the existing conflict retry classifier.
      return 0
    fi
    remaining="$(cp_remaining)"
    if (( SECONDS - last_at >= stall )); then
      TIER_B_SITE_WAIT_STOP=stalled
      TIER_B_SITE_WAIT_SUMMARY="$summary"
      TIER_B_SITE_WAIT_LAST_AT="$last_at"
      TIER_B_SITE_WAIT_ELAPSED="$((SECONDS - started))"
      printf '%s stalled: %s; last progress %ss ago (%ss elapsed).\n' \
        "$description" "$summary" "$((SECONDS - last_at))" "$((SECONDS - started))"
      if [ "$snapshot" = tier_b_site_stack_progress ]; then
        tier_b_site_report_stack_operations
      fi
      return 1
    fi
    if (( remaining <= 1 )); then
      TIER_B_SITE_WAIT_STOP=deadline
      TIER_B_SITE_WAIT_SUMMARY="$summary"
      TIER_B_SITE_WAIT_LAST_AT="$last_at"
      TIER_B_SITE_WAIT_ELAPSED="$((SECONDS - started))"
      if [ "$snapshot" = tier_b_site_stack_progress ]; then
        tier_b_site_report_stack_operations
      fi
      return 1
    fi
    if (( SECONDS >= next_notice )); then
      printf 'Waiting for %s (%ss elapsed, last progress %ss ago)%s.\n' \
        "$description" "$((SECONDS - started))" "$((SECONDS - last_at))" \
        "${running:+; running: $running}"
      next_notice=$((SECONDS + 60))
    fi
    delay=$((stall - (SECONDS - last_at)))
    (( delay <= remaining )) || delay="$remaining"
    (( delay <= interval )) || delay="$interval"
    cp_sleep "$delay"
  done
}

tier_b_site_stack_configure_cluster() {
  local value
  value="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.configureCluster.value -o tsv --only-show-errors 2>/dev/null)" ||
    return 1
  [ "$value" = true ] || [ "$value" = True ]
}

tier_b_site_stack_releases_suspended() {
  local value
  value="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.releasesSuspended.value -o tsv --only-show-errors 2>/dev/null)" ||
    return 1
  [ "$value" = true ] || [ "$value" = True ]
}

tier_b_site_decode_secret() {
  local kubeconfig="$1" secret="$2" expression="$3" output="$4" encoded
  encoded="${output}.base64"
  (umask 077; : >"$encoded"; : >"$output")
  chmod 600 "$encoded" "$output"
  if ! KUBECONFIG="$kubeconfig" kubectl -n local-data get secret "$secret" \
    -o "jsonpath={.data.${expression}}" >"$encoded" 2>/dev/null ||
    [ ! -s "$encoded" ] ||
    ! python3 -c '
import base64
import pathlib
import sys

encoded = pathlib.Path(sys.argv[1]).read_bytes()
pathlib.Path(sys.argv[2]).write_bytes(base64.b64decode(encoded, validate=True))
' "$encoded" "$output" 2>/dev/null ||
    [ ! -s "$output" ]; then
    rm -f -- "$encoded" "$output"
    return 1
  fi
  rm -f -- "$encoded"
}

tier_b_site_run_sql_command() {
  local region="$1" host="$2" script_path="$3" work="$4"
  local network_prefix="$5" pod_prefix="$6"
  local mode="${7:-sql}" port="${8:-}" diagnose="${9:-false}"
  local api_version command_name machine_id url body output state=unknown code=unknown deadline
  local result=1 delete_result=0 line terminal=false remaining read_since
  local read_window="${TIER_B_SITE_RUN_COMMAND_READ_SECONDS:-300}"
  api_version="$(tier_b_site_bom_version 'Azure Arc Run Command API')" || return 1
  command_name="sql-config-${CP_RUN_ID}"
  [ "$mode" != ingress ] || command_name="ingress-probe-${CP_RUN_ID}"
  machine_id="/subscriptions/${TIER_B_SITE_SUBSCRIPTION_ID}/resourceGroups/${RG_SITE}/providers/Microsoft.HybridCompute/machines/${TIER_B_SITE_SQL_VM_NAME}/runCommands/${command_name}"
  url="https://management.azure.com${machine_id}?api-version=${api_version}"
  body="$work/run-command.json"
  output="$work/run-command-response.json"
  (umask 077; : >"$body"; : >"$output")
  chmod 600 "$body" "$output"
  if [ "$mode" = ingress ]; then
    jq -n --arg location "$region" --arg address "$host" --arg port "$port" \
      --arg diagnose "$diagnose" \
      --rawfile script "$script_path" '{
        location: $location,
        properties: {
          source: {script: $script},
          parameters: [{name: "Address", value: $address}, {name: "Port", value: $port},
                       {name: "Diagnose", value: $diagnose}],
          asyncExecution: false, timeoutInSeconds: 60
        }
      }' >"$body" || return 1
  elif ! jq -n --arg location "$region" --arg host "$host" \
    --arg network "$network_prefix" --arg pod "$pod_prefix" \
    --rawfile script "$script_path" --rawfile password "$work/sql-admin-password" \
    --rawfile pfx "$work/sql-server.pfx.base64" \
    --rawfile pfxPassword "$work/sql-server-pfx-password" \
    --rawfile ca "$work/sql-server-ca.base64" '
      {
        location: $location,
        properties: {
          source: {script: $script},
          parameters: [
            {name: "HostName", value: $host},
            {name: "NetworkPrefix", value: $network},
            {name: "PodPrefix", value: $pod}
          ],
          protectedParameters: [
            {name: "SqlAdminPassword", value: ($password | rtrimstr("\n"))},
            {name: "CertificatePfx", value: ($pfx | rtrimstr("\n"))},
            {name: "CertificatePassword", value: ($pfxPassword | rtrimstr("\n"))},
            {name: "CaCertificate", value: ($ca | rtrimstr("\n"))}
          ],
          asyncExecution: false,
          timeoutInSeconds: 1800
        }
      }
    ' >"$body"; then
    echo "Could not prepare the SQL configuration request."
    rm -f -- "$body" "$output"
    return 1
  fi
  if az rest --method put --url "$url" --headers Content-Type=application/json \
    --body "@$body" --only-show-errors --output none >/dev/null 2>"$work/run-command-error.log"; then
    deadline=$((SECONDS + 1800))
    [ "$mode" != ingress ] || deadline=$((SECONDS + 60))
    read_since=$SECONDS
    while (( SECONDS < deadline )); do
      # The Hybrid Compute API returns the instance view without an expand parameter; the
      # request without it is the fallback if the service rejects the parameter.
      if ! CP_AZ_EXPECT_NOT_FOUND=true CP_AZ_RETRY_NOT_FOUND=true \
        az rest --method get --url "${url}&\$expand=instanceView" \
        --only-show-errors --output json >"$output" 2>/dev/null &&
        ! CP_AZ_EXPECT_NOT_FOUND=true CP_AZ_RETRY_NOT_FOUND=true az rest \
          --method get --url "$url" \
          --only-show-errors --output json >"$output" 2>"$work/run-command-error.log"; then
        # A run command can be unreadable for a short time after the create request, so a
        # read fails the step only after the read window without a successful read.
        remaining="$(cp_remaining)"
        if (( SECONDS - read_since >= read_window || remaining <= 1 )); then
          state=unavailable
          code=unknown
          # Only the error code is printed; the message can repeat request values.
          line="$(grep -oE 'ResourceNotFound|(ERROR|INFO): \([A-Za-z0-9_.-]{1,64}\)|"code": ?"[A-Za-z0-9_.-]{1,64}"' \
            "$work/run-command-error.log" 2>/dev/null | head -n 1 |
            sed -E 's/(ERROR|INFO): \(([A-Za-z0-9_.-]+)\)/\2/; s/.*"([A-Za-z0-9_.-]+)"$/\1/' || true)"
          if [ "$mode" != ingress ] && [ "$line" = ResourceNotFound ]; then
            echo "Run command status is not available yet."
          elif [ "$mode" != ingress ] && [ -n "$line" ]; then
            printf 'Run command read error code: %s\n' "$line"
          fi
          break
        fi
        sleep "${CP_WAIT_INTERVAL:-5}"
        continue
      fi
      read_since=$SECONDS
      state="$(jq -r '.properties.instanceView.executionState
        // .properties.provisioningState // "unknown"' "$output" 2>/dev/null || echo unknown)"
      code="$(jq -r '.properties.instanceView.exitCode // "unknown"' "$output" 2>/dev/null ||
        echo unknown)"
      case "${state,,}" in
        succeeded|failed|timedout|timed-out|canceled|cancelled)
          terminal=true
          break
          ;;
        *)
          remaining="$(cp_remaining)"
          if (( remaining <= 1 )); then
            state=TimedOut
            code=unknown
            break
          fi
          sleep "${CP_WAIT_INTERVAL:-5}"
          ;;
      esac
    done
    if [ "$terminal" = false ] && [ "$state" != unavailable ]; then
      state=TimedOut
      code=unknown
    fi
    case "$state" in
      ''|*[!A-Za-z0-9._-]*) state=unknown ;;
    esac
    [[ "$code" =~ ^-?[0-9]+$ ]] || code=unknown
    if [ "$mode" = ingress ]; then
      if [[ "${state,,}" = succeeded ]] && [ "$code" = 0 ]; then
        line="$(jq -r '.properties.instanceView.output // ""' "$output" 2>/dev/null |
          tr -d '\r' || true)"
        if [ "$diagnose" = true ]; then
          jq -ce 'select(type == "object") |
            {ipv4, prefix, routeSource, routePrefix, nextHop, neighbour} |
            with_entries(select(.value | type == "string"))' <<<"$line" 2>/dev/null || true
        else
          [[ "$line" =~ ^(yes\ tls-ok|no\ tls-error|timeout\ timeout)$ ]] && printf '%s\n' "$line"
        fi
      else
        printf 'Ingress run command: state=%s code=%s\n' "$state" "$code" >&2
      fi
    else
      while IFS= read -r line; do
        line="${line%$'\r'}"
        [[ "$line" =~ ^sql-config\ (login|network|firewall|certificate|check|instance):\ (changed|unchanged|passed|failed\ [0-9]+(\ line\ [0-9]+\ [A-Za-z0-9_.+]{1,120}\ [A-Za-z0-9_.-]{1,80})?)$ ]] &&
          printf '%s\n' "$line"
      done < <(jq -r '.properties.instanceView.output // "" | strings | split("\n")[]' \
        "$output" 2>/dev/null || true)
      printf 'SQL configuration run command: state=%s code=%s\n' "$state" "$code"
    fi
    if [[ "${state,,}" = succeeded ]] && [ "$code" = 0 ]; then
      result=0
    else
      [ "$mode" = ingress ] || echo "SQL VM configuration did not succeed."
    fi
  else
    state=Failed
    code=unknown
    if [ "$mode" = ingress ]; then
      printf 'Ingress run command: state=%s code=%s\n' "$state" "$code" >&2
    else
      printf 'SQL configuration run command: state=%s code=%s\n' "$state" "$code"
      echo "SQL VM configuration could not be started."
    fi
    # Only the error code is printed; the message can repeat request values.
    line="$(grep -oE '"code": ?"[A-Za-z0-9.]{1,64}"' "$work/run-command-error.log" 2>/dev/null |
      head -n 1 | sed -E 's/.*"([A-Za-z0-9.]+)"$/\1/' || true)"
    [ "$mode" = ingress ] || [ -z "$line" ] || printf 'Run command error code: %s\n' "$line"
  fi
  rm -f -- "$work/run-command-error.log"

  if ! az rest --method delete --url "$url" --only-show-errors --output none \
    >/dev/null 2>&1; then
    delete_result=1
    echo "Could not remove the temporary run command." >&2
  fi
  rm -f -- "$body" "$output"
  [ "$result" -eq 0 ] && [ "$delete_result" -eq 0 ]
}

tier_b_site_sql_budget_available() {
  local version="$1" remaining
  remaining="$(cp_remaining)"
  if (( remaining <= 1860 )); then
    TIER_B_SITE_FAILED_STEP="configure SQL Server"
    tier_b_site_continue "$CP_RUN_ID" "$version"
    return 1
  fi
  return 0
}

tier_b_site_configure_sql() {
  local region="$1" root="$2" kubeconfig="$3" host manifest work status=0
  local template_json network_prefix pod_prefix
  work="$TIER_B_SITE_TEMP_DIR/sql-config"
  mkdir -m 700 "$work"
  host="sql-${CP_RUN_ID}.cp-tierb.internal"
  manifest="$work/certificate.yaml"
  (umask 077; : >"$manifest")
  chmod 600 "$manifest"
  cat >"$manifest" <<EOF
apiVersion: cert-manager.io/v1
kind: Certificate
metadata:
  name: sql-server
  namespace: local-data
spec:
  secretName: sql-server-tls
  duration: 2160h
  privateKey:
    algorithm: RSA
    size: 2048
  dnsNames:
  - ${host}
  usages:
  - digital signature
  - key encipherment
  - server auth
  issuerRef:
    name: local-ca
    kind: ClusterIssuer
EOF
  KUBECONFIG="$kubeconfig" kubectl -n local-data delete certificate sql-server \
    --ignore-not-found --wait=true >/dev/null 2>&1 || status=1
  KUBECONFIG="$kubeconfig" kubectl -n local-data delete secret sql-server-tls \
    --ignore-not-found --wait=true >/dev/null 2>&1 || status=1
  if [ "$status" -eq 0 ] &&
    KUBECONFIG="$kubeconfig" kubectl apply -f "$manifest" >/dev/null 2>&1; then
    if ! KUBECONFIG="$kubeconfig" kubectl -n local-data wait \
      --for=condition=Ready certificate/sql-server --timeout=300s >/dev/null 2>&1; then
      status=1
    fi
  else
    status=1
  fi
  if [ "$status" -eq 0 ]; then
    for spec in \
      "sql-admin password sql-admin-password" \
      "sql-server-tls tls\\.key sql-server.key" \
      "sql-server-tls tls\\.crt sql-server.crt" \
      "sql-server-tls ca\\.crt sql-server-ca.pem"; do
      read -r secret key filename <<<"$spec"
      if ! tier_b_site_decode_secret "$kubeconfig" "$secret" "$key" "$work/$filename"; then
        status=1
        break
      fi
    done
  fi
  if [ "$status" -eq 0 ]; then
    openssl rand -hex 32 >"$work/sql-server-pfx-password" 2>/dev/null &&
      chmod 600 "$work/sql-server-pfx-password" &&
      openssl pkcs12 -export -in "$work/sql-server.crt" -inkey "$work/sql-server.key" \
        -passout "file:$work/sql-server-pfx-password" \
        -CSP "Microsoft Enhanced Cryptographic Provider v1.0" -LMK \
        -out "$work/sql-server.pfx" >/dev/null 2>&1 &&
      chmod 600 "$work/sql-server.pfx" &&
      openssl x509 -in "$work/sql-server-ca.pem" -outform DER \
        -out "$work/sql-server-ca.cer" >/dev/null 2>&1 &&
      base64 -w0 "$work/sql-server.pfx" >"$work/sql-server.pfx.base64" &&
      base64 -w0 "$work/sql-server-ca.cer" >"$work/sql-server-ca.base64" &&
      chmod 600 "$work/sql-server.pfx.base64" "$work/sql-server-ca.base64" || status=1
  fi
  if [ "$status" -eq 0 ]; then
    template_json="$work/site-template.json"
    if ! bicep build --stdout "$root/infra/tier-b/site.bicep" \
      >"$template_json" 2>/dev/null; then
      status=1
    fi
    network_prefix="$(jq -er '
      [.resources[] | select(.type == "Microsoft.Resources/deployments" and
        .properties.parameters.addressPrefix.value? != null) |
        .properties.parameters.addressPrefix.value] |
      unique | if length == 1 then .[0] else error end
    ' "$template_json" 2>/dev/null)" || status=1
    pod_prefix="$(jq -er '
      [.resources[] | select(.type == "Microsoft.Resources/deployments" and
        .properties.parameters.podCidr.value? != null) |
        .properties.parameters.podCidr.value] |
      unique | if length == 1 then .[0] else error end
    ' "$template_json" 2>/dev/null)" || status=1
    if [ "$status" -eq 0 ] && ! tier_b_site_run_sql_command "$region" "$host" \
      "$root/infra/tier-b/sql/configure-sql.ps1" "$work" \
      "$network_prefix" "$pod_prefix"; then
      status=1
    fi
  fi
  KUBECONFIG="$kubeconfig" kubectl -n local-data delete certificate sql-server \
    --ignore-not-found --wait=true >/dev/null 2>&1 || status=1
  KUBECONFIG="$kubeconfig" kubectl -n local-data delete secret sql-server-tls \
    --ignore-not-found --wait=true >/dev/null 2>&1 || status=1
  rm -f -- "$work"/*
  rmdir "$work" 2>/dev/null || true
  if [ "$status" -ne 0 ]; then
    echo "SQL VM certificate configuration failed."
  fi
  return "$status"
}

tier_b_site_sql_vm_running() {
  local vm response
  vm="$(az resource show --ids "$TIER_B_SITE_SQL_VM_ID" --api-version 2024-01-01 \
    -o json --only-show-errors 2>/dev/null)" || return 1
  response="$(jq -r '
    .properties.status.powerState // .properties.powerState // .properties.powerStateDisplayStatus
      // .properties.status // empty
  ' <<<"$vm")"
  [[ "${response,,}" = *running* ]]
}

tier_b_site_sql_arc_connected() {
  [ "$(az connectedmachine show --name "$TIER_B_SITE_SQL_VM_NAME" --resource-group "$RG_SITE" \
    --query status -o tsv --only-show-errors 2>/dev/null || true)" = Connected ]
}

tier_b_site_sql_ready() {
  tier_b_site_sql_vm_running && tier_b_site_sql_arc_connected
}

tier_b_site_record_step() {
  local name="$1" state="$2" started="$3" elapsed
  elapsed=$((SECONDS - started))
  TIER_B_SITE_ROWS+="${name}"$'\t'"${state}"$'\t'"${elapsed}s"$'\n'
}

tier_b_site_continue() {
  TIER_B_SITE_ROWS+="${TIER_B_SITE_FAILED_STEP}"$'\t'"In progress"$'\t'"ongoing"$'\n'
  if [ -n "$TIER_B_SITE_ROWS" ]; then
    printf '%s\n' "$TIER_B_SITE_ROWS" | cp_table "Step" "State" "Duration"
  fi
  # shellcheck disable=SC2034
  TIER_B_SITE_CONTINUATION=true
}

tier_b_site_sql_extension_state() {
  local state error_file error status
  error_file="$(mktemp)" || return 1
  if state="$(CP_AZ_EXPECT_NOT_FOUND=true \
    az connectedmachine extension show \
    --machine-name "$TIER_B_SITE_SQL_VM_NAME" \
    --name WindowsAgent.SqlServer --resource-group "$RG_SITE" \
    --query provisioningState -o tsv --only-show-errors 2>"$error_file")"; then
    rm -f -- "$error_file"
    state="$(awk 'NF { line = $0 } END { print line }' <<<"$state")"
    [[ "$state" =~ ^[A-Za-z][A-Za-z0-9_-]*$ ]] || state=unknown
    printf '%s\n' "$state"
  else
    status=$?
    error="$(<"$error_file")"
    rm -f -- "$error_file"
    [ "$status" -ne 75 ] || return 75
    if cp_is_not_found "$error"; then
      echo not-found
    else
      echo "Could not read the SQL Server extension state." >&2
      return 1
    fi
  fi
}

tier_b_site_wait_sql_extension() {
  local state previous="" started="$SECONDS" changed="$SECONDS" elapsed remaining delay status
  local stall="${CP_SQL_EXTENSION_STALL_SECONDS:-3600}"
  [[ "$stall" =~ ^[1-9][0-9]*$ ]] || return 1
  while true; do
    status=0
    state="$(tier_b_site_sql_extension_state)" || status=$?
    (( status == 0 )) || return "$status"
    if [ "$state" != "$previous" ]; then
      elapsed=$((SECONDS - started))
      printf 'SQL Server extension provisioning state: %s (elapsed %ss)\n' "$state" "$elapsed"
      previous="$state"
      changed=$SECONDS
    fi
    case "${state,,}" in
      not-found|succeeded|failed|canceled|cancelled) return 0 ;;
    esac
    remaining="$(cp_remaining)"
    (( remaining > 1 )) || return 2
    if (( SECONDS - changed >= stall )); then
      printf 'SQL Server extension stalled in state %s.\n' "$state" >&2
      return 4
    fi
    delay=60
    if (( delay > stall - (SECONDS - changed) )); then
      delay=$((stall - (SECONDS - changed)))
    fi
    (( delay <= remaining )) || delay="$remaining"
    status=0
    cp_sleep "$delay" || status=$?
    if (( status != 0 )); then
      [ "$status" -eq 75 ] && return 75
      return 1
    fi
  done
}

tier_b_site_wait_stack() {
  local version="$1" remaining
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$version"
    return 0
  fi
  if ! tier_b_site_wait_progress "Tier B site stack deployment" \
    tier_b_site_stack_finished tier_b_site_stack_progress; then
    case "$TIER_B_SITE_WAIT_STOP" in
      stalled) return 4 ;;
      terminal) return 1 ;;
      deadline)
        remaining="$(cp_remaining)"
        if (( remaining <= 1 )); then
          tier_b_site_continue "$CP_RUN_ID" "$version"
          return 0
        fi
        return 75 ;;
      *) return 1 ;;
    esac
  fi
  tier_b_site_stack_succeeded || {
    if tier_b_site_has_transient_failures; then
      printf 'Resuming after transient deployment failure (%s).\n' \
        "${TIER_B_SITE_TRANSIENT_CODES:-unknown}"
      return 0
    fi
    echo "Tier B site stack deployment did not succeed."
    return 1
  }
}

tier_b_site_secret_version() {
  local key_vault_id="$1" secret_name="$2" response
  response="$(az rest --method get \
    --url "https://management.azure.com${key_vault_id}/secrets/${secret_name}?api-version=2023-07-01" \
    --output json --only-show-errors 2>/dev/null)" || return 1
  jq -er --arg secret "$secret_name" '
    .properties.secretUriWithVersion
    | strings
    | capture("^https://[^/]+/secrets/(?<name>[A-Za-z0-9-]+)/(?<version>[A-Fa-f0-9]{32})$")
    | select(.name == $secret)
    | .version
  ' <<<"$response"
}

tier_b_site_extend_sql_secret_expiry() {
  local key_vault_id="$1" secret_name="$2" url expiry body before after
  url="https://management.azure.com${key_vault_id}/secrets/${secret_name}?api-version=2023-07-01"
  before="$(tier_b_site_secret_version "$key_vault_id" "$secret_name")" || {
    echo "Could not verify the SQL administrator secret version; remove the run with ./deploy.sh tier-b-down $CP_RUN_ID."
    return 1
  }
  expiry="$(date -u -d '+2 days' +%s)" || return 1
  body="$(jq -cn --argjson expiry "$expiry" \
    '{properties:{attributes:{exp:$expiry}}}')" || return 1
  if ! az rest --method patch --url "$url" --headers Content-Type=application/json \
    --body "$body" --output none --only-show-errors >/dev/null 2>&1; then
    echo "Could not extend the SQL administrator secret expiry; remove the run with ./deploy.sh tier-b-down $CP_RUN_ID."
    return 1
  fi
  after="$(tier_b_site_secret_version "$key_vault_id" "$secret_name")" || {
    echo "Could not verify the SQL administrator secret version after extending its expiry; remove the run with ./deploy.sh tier-b-down $CP_RUN_ID."
    return 1
  }
  [ "$before" = "$after" ] || {
    echo "The SQL administrator secret version changed while extending its expiry; remove the run with ./deploy.sh tier-b-down $CP_RUN_ID."
    return 1
  }
}

tier_b_site_has_transient_failures() {
  local deployment_id codes
  TIER_B_SITE_TRANSIENT_CODES=""
  deployment_id="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query deploymentId -o tsv --only-show-errors 2>/dev/null)" || return 1
  [[ "$deployment_id" =~ ^/subscriptions/[^/]+/resourceGroups/([^/]+)/providers/Microsoft\.Resources/deployments/([^/]+)$ ]] ||
    return 1
  codes="$(cp_failed_operations "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" 0 false |
    awk -F '\t' '
      NF {
        total++
        code = tolower($4)
        status = tolower($3)
        permanent = code ~ /(invalid|validation|authoriz|forbidden|badrequest|quota|notfound|unsupported)/
        if (!permanent && code != "resourcedeploymentfailure" &&
            (code ~ /^(conflict|operationinprogress|anotheroperationinprogress|hcrp409|toomanyrequests|throttled|throttling|internalservererror|serviceunavailable|badgateway|gatewaytimeout)$/ ||
             status == "409" || status == "429" || status ~ /^5[0-9][0-9]$/ ||
             code == "429" || code ~ /^5[0-9][0-9]$/)) {
          transient++
          label = $4
          if (label !~ /^[A-Za-z0-9._-]+$/ || label == "-") label = $3
          if (label !~ /^[A-Za-z0-9._-]+$/ || label == "-") label = "unknown"
          if (!seen[tolower(label)]++) labels = labels (labels == "" ? "" : ", ") label
        }
      }
      END { if (!total || total != transient) exit 1; print labels }
    ')" || return 1
  TIER_B_SITE_TRANSIENT_CODES="$codes"
}

tier_b_site_apply_stack() {
  local version="$1" root="$2" parameters="$3" remaining attempt retry_attempt status extension_state
  TIER_B_SITE_FAILED_STEP="apply the Tier B site stack"
  # Allow two extra SQL extension conflict retries while provisioning is active.
  attempt=0
  while true; do
    attempt=$((attempt + 1))
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$version"
      return 0
    fi
    status=0
    tier_b_site_wait_sql_extension || status=$?
    if (( status != 0 )); then
      if (( status == 2 || status == 75 )); then
        tier_b_site_continue "$CP_RUN_ID" "$version"
        return 0
      fi
      return "$status"
    fi
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$version"
      return 0
    fi
    status=0
    CP_STACK_NO_WAIT=true CP_STACK_EXTERNAL_RETRY=true \
      cp_stack_up "$TIER_B_SITE_STACK" "$RG_SITE" \
      "$root/infra/tier-b/site.bicep" "$parameters" none || status=$?
    if (( status != 0 )); then
      (( status == 75 && attempt < 4 )) || return 1
      status=0
      cp_az_retry_delay "$attempt" || status=$?
      if (( status != 0 )); then
        (( status == 124 )) || return 1
        tier_b_site_continue "$CP_RUN_ID" "$version"
        return 0
      fi
      continue
    fi
    # shellcheck disable=SC2034
    TIER_B_SITE_STACK_APPLIED=true
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$version"
      return 0
    fi
    if CP_AZ_RETRY_NOT_FOUND=true tier_b_site_wait_progress "Tier B site stack deployment" \
      tier_b_site_stack_finished tier_b_site_stack_progress; then
      if tier_b_site_stack_succeeded; then
        return 0
      fi
      if tier_b_site_has_transient_failures; then
        if (( attempt >= 6 )); then
          echo "Tier B site stack deployment did not succeed."
          return 1
        fi
        retry_attempt="$attempt"
        if [ "$attempt" -ge 4 ]; then
          extension_state=""
          if [[ ", ${TIER_B_SITE_TRANSIENT_CODES,,}, " == *", hcrp409, "* ]]; then
            status=0
            extension_state="$(tier_b_site_sql_extension_state)" || status=$?
            if (( status == 75 )); then
              tier_b_site_continue "$CP_RUN_ID" "$version"
              return 0
            fi
            (( status == 0 )) || return "$status"
          fi
          case "${extension_state,,}" in
            creating|updating|installing|running|accepted|inprogress|provisioning|pending|notstarted)
              retry_attempt=3 ;;
            *) echo "Tier B site stack deployment did not succeed."; return 1 ;;
          esac
        fi
        printf 'Transient deployment failure (%s), attempt %s.\n' \
          "${TIER_B_SITE_TRANSIENT_CODES:-unknown}" "$attempt" >&2
        status=0
        cp_az_retry_delay "$retry_attempt" || status=$?
        if (( status != 0 )); then
          (( status == 124 )) || return 1
          tier_b_site_continue "$CP_RUN_ID" "$version"
          return 0
        fi
        continue
      fi
      echo "Tier B site stack deployment did not succeed."
      return 1
    fi
    [ "$TIER_B_SITE_WAIT_STOP" = deadline ] || return 1
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$version"
      return 0
    fi
    return 1
  done
  return 1
}

# Prints error codes for a failed Tier B site stack and the resources it could not manage.
tier_b_site_report_stack_error() {
  local stack="$1" json rows
  json="$(az stack group show --name "$stack" --resource-group "$RG_SITE" \
    --query "{error: error, failedResources: failedResources}" -o json \
    --only-show-errors 2>/dev/null)" || return 0
  rows="$(jq -r '
    [.error | .. | objects | select(has("code"))
      | [(.code | tostring | gsub("[\t\r\n|`]"; " "))]] | unique | .[0:12][] | @tsv
  ' <<<"$json" 2>/dev/null || true)"
  [ -z "$rows" ] || printf '%s\n' "$rows" | cp_table "Stack error code"
  rows="$(jq -r '
    [.failedResources[]? | [((.id // "-") | split("/") | .[-2:] | join("/")
      | gsub("[\t\r\n|`]"; " ")),
      ((.error.code // "-") | tostring | gsub("[\t\r\n|`]"; " "))]]
    | unique | .[0:12][] | @tsv
  ' <<<"$json" 2>/dev/null || true)"
  [ -z "$rows" ] || printf '%s\n' "$rows" | cp_table "Failed resource" "Code"
}

tier_b_site_report_failure() {
  local stack_state releases_suspended connection flux rows cluster node_pools sql_vm sql_arc sql_extension
  local offered
  [ -n "${CP_RUN_ID:-}" ] || return 0
  echo "Failed step: ${TIER_B_SITE_FAILED_STEP:-unknown}"
  if [ -n "${TIER_B_SITE_WAIT_STOP:-}" ] && [ -n "${TIER_B_SITE_WAIT_LAST_AT:-}" ]; then
    echo "Wait failure:"
    printf 'Wait: %s\nStop reason: %s\nLast observed progress: %s\n' \
      "$TIER_B_SITE_WAIT_DESCRIPTION" "$TIER_B_SITE_WAIT_STOP" "$TIER_B_SITE_WAIT_SUMMARY"
    printf 'Last progress: %ss ago; wait elapsed: %ss.\n' \
      "$((SECONDS - TIER_B_SITE_WAIT_LAST_AT))" "$TIER_B_SITE_WAIT_ELAPSED"
  fi
  stack_state="$(cp_stack_state "${TIER_B_SITE_STACK:-$(tier_b_site_stack_name "$CP_RUN_ID")}" \
    "$RG_SITE" 2>/dev/null || echo unavailable)"
  releases_suspended="$(az stack group show --name "${TIER_B_SITE_STACK:-$(tier_b_site_stack_name "$CP_RUN_ID")}" \
    --resource-group "$RG_SITE" --query parameters.releasesSuspended.value -o tsv \
    --only-show-errors 2>/dev/null || echo unavailable)"
  case "$releases_suspended" in
    true|True) releases_suspended=true ;;
    false|False) releases_suspended=false ;;
    *) releases_suspended=unknown ;;
  esac
  connection="$(az connectedk8s show --name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" --query connectivityStatus -o tsv \
    --only-show-errors 2>/dev/null || echo unavailable)"
  flux="$(az k8s-configuration flux list --cluster-name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null || echo '[]')"
  rows="$(jq -r '.[] | [.name, (.complianceState // "unknown")] | @tsv' \
    <<<"$flux" 2>/dev/null || true)"
  printf 'Stack state: %s\nReleases suspended: %s\nCluster connectivity: %s\n' \
    "$stack_state" "$releases_suspended" "$connection"
  if [ "$stack_state" = failed ]; then
    tier_b_site_report_stack_error \
      "${TIER_B_SITE_STACK:-$(tier_b_site_stack_name "$CP_RUN_ID")}" || true
    cp_report_stack_failure "${TIER_B_SITE_STACK:-$(tier_b_site_stack_name "$CP_RUN_ID")}" \
      "$RG_SITE" || true
  fi
  printf '%s\n' "$rows" | cp_table "Flux configuration" "Compliance"
  if [ "${TIER_B_SITE_FLUX_REPORTED:-false}" != true ]; then
    tier_b_site_report_flux_objects "$flux" || true
  fi
  # The aksarc extension can print a privacy notice before its first JSON document, so both
  # reads go through the JSON normaliser.
  cluster="$(az aksarc show --name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" -o json --only-show-errors 2>/dev/null |
    tier_b_site_normalise_json 2>/dev/null |
    jq -r '(.properties.provisioningState? // .provisioningState? // empty) | strings' \
      2>/dev/null | head -n 1 || true)"
  [ -n "$cluster" ] || cluster=unavailable
  node_pools="$(az aksarc nodepool list --cluster-name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" -o json --only-show-errors 2>/dev/null |
    tier_b_site_normalise_json 2>/dev/null |
    jq -r '.[]? | [(.name // "unknown"),
      (.properties.provisioningState? // .provisioningState? // "unknown")] | @tsv' \
      2>/dev/null || true)"
  sql_vm="$(az resource show --ids "${TIER_B_SITE_SQL_VM_ID:-}" --api-version 2024-01-01 \
    --query properties.provisioningState -o tsv --only-show-errors 2>/dev/null || echo unavailable)"
  sql_arc="$(az connectedmachine show --name "${TIER_B_SITE_SQL_VM_NAME:-}" \
    --resource-group "$RG_SITE" --query status -o tsv --only-show-errors 2>/dev/null ||
    echo unavailable)"
  sql_extension=unavailable
  if [ -n "${TIER_B_SITE_SQL_VM_NAME:-}" ]; then
    sql_extension="$(tier_b_site_sql_extension_state 2>/dev/null || echo unavailable)"
  fi
  printf '%s\t%s\n' "Cluster" "$cluster" |
    cp_table "Resource" "Provisioning state"
  printf '%s\n' "$node_pools" | cp_table "Node pool" "Provisioning state"
  if [ "$connection" = Connected ]; then
    offered="$(tier_b_site_cluster_extension_versions microsoft.arcnetworking || true)"
    [ -z "$offered" ] ||
      printf 'Azure Arc networking extension versions offered for the cluster: %s\n' \
        "$(tier_b_site_join_lines "$offered")"
  fi
  printf '%s\t%s\n' "SQL VM" "$sql_vm" "SQL Arc machine" "$sql_arc" \
    "SQL Server extension" "$sql_extension" |
    cp_table "Resource" "State"
}

tier_b_site_prepare_acr_token() {
  local registry scope_map scope_map_name
  registry="${TIER_B_SITE_REGISTRY_LOGIN_SERVER%%.*}"
  scope_map="$(az acr token show --name "$TIER_B_SITE_PULL_TOKEN_NAME" --registry "$registry" \
    --resource-group "$RG_PLATFORM" --query scopeMapId -o tsv --only-show-errors)" || return 1
  scope_map_name="${scope_map##*/}"
  TIER_B_SITE_TOKEN="tierb-${CP_RUN_ID}"
  if ! az acr token show --name "$TIER_B_SITE_TOKEN" --registry "$registry" \
    --resource-group "$RG_PLATFORM" --output none --only-show-errors >/dev/null 2>&1; then
    az acr token create --name "$TIER_B_SITE_TOKEN" --registry "$registry" \
      --resource-group "$RG_PLATFORM" --scope-map "$scope_map_name" \
      --output none --only-show-errors >/dev/null
  fi
}

tier_b_site_wait_image_deletion() {
  local image_id="$1" started="$SECONDS" remaining delay status
  local stall="${CP_IMAGE_STALL_SECONDS:-1800}" interval="${CP_WAIT_INTERVAL:-15}"
  [[ "$stall" =~ ^[1-9][0-9]*$ && "$interval" =~ ^[0-9]+$ ]] || return 1
  while true; do
    tier_b_resource_absent_id "$image_id" && return 0
    remaining="$(cp_remaining)"
    (( remaining > 1 )) || return 2
    if (( SECONDS - started >= stall )); then
      echo "SQL gallery image deletion stalled; the earlier image is still present." >&2
      return 4
    fi
    delay=$interval
    (( delay <= remaining )) || delay=$remaining
    (( delay <= stall - (SECONDS - started) )) || delay=$((stall - (SECONDS - started)))
    status=0
    cp_sleep "$delay" || status=$?
    if (( status != 0 )); then
      [ "$status" -ne 75 ] || return 2
      return "$status"
    fi
  done
}

tier_b_site_create_sql_image() {
  local region="$1" custom_location="$2" disk_name disk_exists sas_file body_file
  local subscription image_id image_state remaining
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  disk_name="sqlimg${CP_RUN_ID#r}"
  subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  image_id="/subscriptions/${subscription}/resourceGroups/${RG_SITE}/providers/Microsoft.AzureStackHCI/galleryImages/${TIER_B_SITE_IMAGE}"
  if az resource show --ids "$image_id" --api-version 2024-01-01 -o json \
    --only-show-errors >/dev/null 2>&1; then
    image_state="$(tier_b_site_image_state "$image_id")"
    case "${image_state,,}" in
      succeeded)
        tier_b_site_cleanup_import_disk "$disk_name"
        return
        ;;
      accepted|creating|updating|running|inprogress|provisioning)
        tier_b_site_image_progress "$image_id" 0
        tier_b_site_wait_image "$image_id" || return
        tier_b_site_cleanup_import_disk "$disk_name"
        return
        ;;
      failed|canceled|cancelled)
        tier_b_site_image_progress "$image_id" 0
        echo "The earlier SQL gallery image import did not succeed; the image is imported again."
        az resource delete --ids "$image_id" --api-version 2024-01-01 \
          --only-show-errors --output none >/dev/null || return 1
        tier_b_site_wait_image_deletion "$image_id" || return $?
        ;;
      deleting)
        tier_b_site_wait_image_deletion "$image_id" || return $?
        ;;
      *)
        printf 'SQL gallery image state is unavailable (%s).\n' \
          "$(tr -cd 'A-Za-z' <<<"$image_state" | cut -c1-30)"
        return 1
        ;;
    esac
  fi
  disk_exists=false
  if az disk show --resource-group "$RG_SITE" --name "$disk_name" \
    --only-show-errors --output none >/dev/null 2>&1; then
    disk_exists=true
  fi
  if [ "$disk_exists" = false ]; then
    local image_reference
    image_reference="$(tier_b_site_bom_value \
      'SQL Server 2025 on Windows Server 2025, Enterprise Developer' source)" || return 1
    az disk create --resource-group "$RG_SITE" --name "$disk_name" --location "$CP_LOCATION" \
      --image-reference "$image_reference" \
      --os-type Windows --hyper-v-generation V2 --only-show-errors --output none >/dev/null || {
      echo "The SQL image disk could not be created."
      return 1
    }
  fi
  sas_file="$TIER_B_SITE_TEMP_DIR/sql-image-sas"
  body_file="$TIER_B_SITE_TEMP_DIR/sql-image-request.json"
  (umask 077; : >"$sas_file"; : >"$body_file")
  chmod 600 "$sas_file" "$body_file"
  # Current Azure CLI versions return the property as accessSAS, as the REST API names it;
  # earlier versions returned accessSas.
  if ! az disk grant-access --resource-group "$RG_SITE" --name "$disk_name" \
    --duration-in-seconds 86400 --query "accessSAS || accessSas" -o tsv \
    --only-show-errors >"$sas_file"; then
    echo "Read access to the SQL image disk could not be granted."
    return 1
  fi
  if ! grep -q '[^[:space:]]' "$sas_file" || grep -qx None "$sas_file"; then
    echo "The SQL image disk returned no access URL."
    return 1
  fi
  jq -n --arg location "$region" --arg customLocation "$custom_location" \
    --arg run "$CP_RUN_ID" --rawfile imagePath "$sas_file" '
      {location:$location,
       tags:{project:"agents-on-the-critical-path",layer:"tier-b-site",run:$run},
       extendedLocation:{type:"CustomLocation",name:$customLocation},
       properties:{imagePath:($imagePath | rtrimstr("\n")),osType:"Windows",hyperVGeneration:"V2"}}
    ' >"$body_file" || return 1
  az rest --method put --url "https://management.azure.com${image_id}?api-version=2024-01-01" \
    --headers Content-Type=application/json --body "@$body_file" \
    --only-show-errors --output none >"$TIER_B_SITE_TEMP_DIR/image-import.log" \
    2>&1 || {
      echo "SQL gallery image import could not be started."
      return 1
    }
  CP_AZ_RETRY_NOT_FOUND=true tier_b_site_wait_image "$image_id" || return
  tier_b_site_cleanup_import_disk "$disk_name"
}

tier_b_site_image_state() {
  az resource show --ids "$1" --api-version 2024-01-01 \
    --query properties.provisioningState -o tsv --only-show-errors 2>/dev/null || echo unknown
}

tier_b_site_image_succeeded() {
  [ "$(tier_b_site_image_state "$1")" = Succeeded ]
}

# Prints the state, progress and downloaded size of the SQL gallery image import, and the error
# code of a failed import. The error message is never printed, because it can contain the
# access URL of the source disk.
tier_b_site_image_progress() {
  local image_id="$1" elapsed="$2" image summary
  image="$(az resource show --ids "$image_id" --api-version 2024-01-01 -o json \
    --only-show-errors 2>/dev/null)" || image='{}'
  summary="$(jq -r '
    def clean: tostring | gsub("[^A-Za-z0-9_.-]"; "") | .[0:40];
    [(.properties.provisioningState // "unknown" | clean),
     (.properties.status.progressPercentage // "unknown" | clean),
     (.properties.status.downloadStatus.downloadSizeInMB // "unknown" | clean),
     (.properties.status.errorCode // "" | clean)]
    | "state \(.[0]), progress \(.[1]) percent, downloaded \(.[2]) MB"
      + (if .[3] == "" then "" else ", error code \(.[3])" end)
  ' <<<"$image" 2>/dev/null)" || summary="state unavailable"
  printf 'SQL gallery image import: %s (%ss elapsed).\n' "$summary" "$elapsed"
}

# Waits for the SQL gallery image import within the command deadline, printing its progress
# every five minutes. Returns 0 when the import succeeded, 1 when it failed and 2 when the
# deadline is reached, so that the command can return a resumable status.
tier_b_site_wait_image() {
  local image_id="$1" started="$SECONDS" next_progress state remaining delay
  local image metrics percent size max_percent="" max_size="" last_at="$SECONDS" seen_pending=false
  local stall="${CP_IMAGE_STALL_SECONDS:-1800}"
  local CP_AZ_WAIT_DEADLINE
  local interval="${CP_WAIT_INTERVAL:-30}" progress_interval="${CP_IMAGE_PROGRESS_INTERVAL:-300}"
  [[ "$stall" =~ ^[0-9]+$ ]] && (( stall > 0 )) || stall=1800
  TIER_B_SITE_PROGRESS_OBSERVED=false
  next_progress=$((SECONDS + progress_interval))
  while true; do
    # shellcheck disable=SC2034
    CP_AZ_WAIT_DEADLINE=$((last_at + stall + 1))
    state="$(tier_b_site_image_state "$image_id")"
    case "${state,,}" in
      succeeded)
        [ "$seen_pending" = false ] || TIER_B_SITE_PROGRESS_OBSERVED=true
        return 0
        ;;
      failed|canceled|cancelled)
        tier_b_site_image_progress "$image_id" "$((SECONDS - started))"
        echo "The SQL gallery image import failed; run the command again to import the image again."
        return 1
        ;;
    esac
    seen_pending=true
    image="$(az resource show --ids "$image_id" --api-version 2024-01-01 -o json \
      --only-show-errors 2>/dev/null)" || image=""
    metrics="$(jq -r '
      def metric: if type == "number" and . >= 0 then tostring else "unknown" end;
      [(.properties.status.progressPercentage | metric),
       (.properties.status.downloadStatus.downloadSizeInMB | metric)] | join(" ")
    ' <<<"$image" 2>/dev/null)" || metrics="unknown unknown"
    read -r percent size <<<"$metrics"
    if [ "$percent" != unknown ] && [ -n "$percent" ]; then
      if [ -n "$max_percent" ] &&
        awk -v value="$percent" -v maximum="$max_percent" 'BEGIN { exit !(value > maximum) }'; then
        last_at="$SECONDS"
        TIER_B_SITE_PROGRESS_OBSERVED=true
      fi
      if [ -z "$max_percent" ] ||
        awk -v value="$percent" -v maximum="$max_percent" 'BEGIN { exit !(value > maximum) }'; then
        max_percent="$percent"
      fi
    fi
    if [ "$size" != unknown ] && [ -n "$size" ]; then
      if [ -n "$max_size" ] &&
        awk -v value="$size" -v maximum="$max_size" 'BEGIN { exit !(value > maximum) }'; then
        last_at="$SECONDS"
        # Consumed by the shared Tier B progress waiter.
        # shellcheck disable=SC2034
        TIER_B_SITE_PROGRESS_OBSERVED=true
      fi
      if [ -z "$max_size" ] ||
        awk -v value="$size" -v maximum="$max_size" 'BEGIN { exit !(value > maximum) }'; then
        max_size="$size"
      fi
    fi
    if (( SECONDS >= next_progress )); then
      tier_b_site_image_progress "$image_id" "$((SECONDS - started))"
      next_progress=$((SECONDS + progress_interval))
    fi
    remaining="$(cp_remaining)"
    if (( SECONDS - last_at >= stall )); then
      tier_b_site_image_progress "$image_id" "$((SECONDS - started))"
      printf 'SQL gallery image import stalled: progress %s percent, downloaded %s MB; last progress %ss ago (%ss elapsed).\n' \
        "${max_percent:-unknown}" "${max_size:-unknown}" "$((SECONDS - last_at))" "$((SECONDS - started))"
      return 1
    fi
    if (( remaining <= 5 )); then
      tier_b_site_image_progress "$image_id" "$((SECONDS - started))"
      return 2
    fi
    delay=$((stall - (SECONDS - last_at)))
    (( delay <= remaining - 5 )) || delay=$((remaining - 5))
    (( delay <= interval )) || delay="$interval"
    cp_sleep "$delay"
  done
}

tier_b_site_cleanup_import_disk() {
  local disk_name="$1"
  if az disk show --resource-group "$RG_SITE" --name "$disk_name" \
    --only-show-errors --output none >/dev/null 2>&1; then
    az disk revoke-access --resource-group "$RG_SITE" --name "$disk_name" \
      --only-show-errors --output none >/dev/null 2>&1 || true
    az disk delete --resource-group "$RG_SITE" --name "$disk_name" --yes \
      --only-show-errors --output none >/dev/null || return 1
  fi
}

tier_b_site_start_proxy() {
  local kubeconfig="$1" log="$2" pgid=""
  setsid az connectedk8s proxy --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --file "$kubeconfig" --only-show-errors >"$log" 2>&1 &
  TIER_B_SITE_PROXY_PID=$!
  export TIER_B_SITE_PROXY_PID
  for _ in {1..20}; do
    pgid="$(ps -o pgid= -p "$TIER_B_SITE_PROXY_PID" | tr -d '[:space:]' || true)"
    [ "$pgid" = "$TIER_B_SITE_PROXY_PID" ] && return 0
    kill -0 "$TIER_B_SITE_PROXY_PID" 2>/dev/null || break
    /bin/sleep 0.05
  done
  echo "The Tier B cluster-connect proxy could not start in its own process group."
  kill "$TIER_B_SITE_PROXY_PID" >/dev/null 2>&1 || true
  wait "$TIER_B_SITE_PROXY_PID" >/dev/null 2>&1 || true
  TIER_B_SITE_PROXY_PID=""
  return 1
}

tier_b_site_proxy_ready() {
  local kubeconfig="$1"
  KUBECONFIG="$kubeconfig" kubectl get --raw=/readyz >/dev/null 2>&1
}

tier_b_site_proxy_group_exists() {
  ps -eo pgid=,stat= | awk -v group="$1" '$1 == group { found=1 } END { exit !found }'
}

tier_b_site_proxy_group_running() {
  ps -eo pgid=,stat= |
    awk -v group="$1" '$1 == group && $2 !~ /^Z/ { found=1 } END { exit !found }'
}

tier_b_site_stop_proxy() {
  local pid="${TIER_B_SITE_PROXY_PID:-}" deadline
  [ -n "$pid" ] || return 0
  kill -TERM -- "-$pid" >/dev/null 2>&1 || true
  deadline=$((SECONDS + 10))
  while tier_b_site_proxy_group_running "$pid" && (( SECONDS < deadline )); do
    /bin/sleep 0.1
  done
  if tier_b_site_proxy_group_running "$pid"; then
    kill -KILL -- "-$pid" >/dev/null 2>&1 || true
    deadline=$((SECONDS + 20))
  fi
  while tier_b_site_proxy_group_running "$pid" && (( SECONDS < deadline )); do
    /bin/sleep 0.1
  done
  if tier_b_site_proxy_group_running "$pid"; then
    echo "The cluster-connect proxy did not stop."
    TIER_B_SITE_PROXY_PID=""
    return 0
  fi
  wait "$pid" >/dev/null 2>&1 || true
  while tier_b_site_proxy_group_exists "$pid" && (( SECONDS < deadline )); do
    /bin/sleep 0.1
  done
  if tier_b_site_proxy_group_exists "$pid"; then
    echo "The cluster-connect proxy did not stop."
  fi
  TIER_B_SITE_PROXY_PID=""
}

tier_b_site_renew_proxy() {
  local kubeconfig="$1" log="$2" started age
  if [ -n "${TIER_B_SITE_PROXY_PID:-}" ]; then
    started="${TIER_B_SITE_PROXY_STARTED_AT:-$SECONDS}"
    age=$((SECONDS - started))
    if kill -0 "$TIER_B_SITE_PROXY_PID" 2>/dev/null &&
      (( age < 2400 )) && tier_b_site_proxy_ready "$kubeconfig"; then
      TIER_B_SITE_PROXY_LAST_CHECKED_AT=$SECONDS
      return 0
    fi
    tier_b_site_stop_proxy
  fi
  cp_keep_signed_in
  tier_b_site_start_proxy "$kubeconfig" "$log" || return 1
  TIER_B_SITE_PROXY_STARTED_AT=$SECONDS
  cp_wait "cluster-connect proxy" 120 tier_b_site_proxy_ready "$kubeconfig" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_PROXY_LAST_CHECKED_AT=$SECONDS
}

tier_b_site_any_cloud_site_configured() {
  local stacks names name configured
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json \
    --only-show-errors 2>/dev/null)" || return 2
  jq -e 'type == "array"' <<<"$stacks" >/dev/null || return 2
  names="$(jq -r '.[] | .name | select(type == "string" and startswith("cp-site-"))' \
    <<<"$stacks")" || return 2
  [ -n "$names" ] || return 1
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    configured="$(cp_stack_output "$name" "$RG_SITE" clusterConfigurationApplied)" || return 2
    if jq -e 'if . == true or . == "true" then true else false end' \
      <<<"$configured" >/dev/null; then
      return 0
    fi
  done <<<"$names"
  return 1
}

tier_b_site_test_configuration_compliant() {
  local configuration
  configuration="$(az k8s-configuration flux show --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters \
    --name release-tier-a-tests -o json --only-show-errors 2>/dev/null)" || return 1
  jq -e '(.complianceState // .properties.complianceState // "") == "Compliant"' \
    <<<"$configuration" >/dev/null
}

tier_b_site_set_extra_namespace_variables() {
  local variables="$1" parameters="$2" root="$3" key_vault_id="$4" current remaining
  current="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters -o json --only-show-errors 2>/dev/null)" || return 1
  # The stack reports every parameter with all of its fields, including null ones such as
  # expression, which a new deployment refuses; each parameter keeps only its value or reference.
  jq -e --argjson variables "$variables" --arg vault "$key_vault_id" \
    --arg secret "tierb-${CP_RUN_ID}-sql" '
    def parameter:
      if type == "object" and (.reference // null) != null then {reference: .reference}
      elif type == "object" then {value: .value}
      else {value: .} end;
    (if has("parameters") then .parameters else . end)
    | map_values(parameter)
    | .extraNamespaceVariables = {value: $variables}
    | .sqlAdminPassword = {
        reference: {keyVault: {id: $vault}, secretName: $secret}
      }
    | {parameters: .}
  ' <<<"$current" >"$parameters" || return 1
  chmod 600 "$parameters"
  tier_b_site_extend_sql_secret_expiry "$key_vault_id" "tierb-${CP_RUN_ID}-sql" || return 1
  CP_STACK_NO_WAIT=true cp_stack_up "$TIER_B_SITE_STACK" "$RG_SITE" \
    "$root/infra/tier-b/site.bicep" "$parameters" none || return 1
  remaining="$(cp_remaining)"
  if (( remaining > 1 )); then
    cp_wait "Tier B test Flux configuration" "$remaining" tier_b_site_stack_finished || return 1
    tier_b_site_stack_succeeded || return 1
  fi
}

tier_b_site_reset_test_namespace_variables() {
  local parameters current parameters_file root status
  parameters="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters -o json --only-show-errors 2>/dev/null)" || return 1
  current="$(jq -cer '
    .extraNamespaceVariables.value // {}
    | select(type == "object")
    | tojson
  ' <<<"$parameters")" || {
    echo "Could not verify Tier B test namespace variables."
    return 1
  }
  [ "$current" = '{}' ] && return 0
  parameters_file="$TIER_B_SITE_TEMP_DIR/reset-test-namespace-variables.json"
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)" || return 1
  tier_b_site_set_extra_namespace_variables '{}' "$parameters_file" "$root" \
    "$TIER_B_KEY_VAULT_ID" || return 1
  if tier_b_site_wait_progress "Tier B Flux configurations to settle" \
    tier_b_site_flux_settled tier_b_site_flux_progress all; then
    return 0
  else
    status=$?
  fi
  case "$TIER_B_SITE_WAIT_STOP" in
    stalled) return 4 ;;
    deadline) return 75 ;;
    *) return "$status" ;;
  esac
}
