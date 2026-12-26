#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-k8s-upgrade <run> [<version>]
# Upgrades the Kubernetes control plane and node pools of the Tier B site.
set -euo pipefail
# shellcheck source=scripts/azure-ops.d/_tier_b_site.sh
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

upgrade_read_error() {
  local step="$1" error_file="$2" code
  if cp_wait_transient_error "$(<"$error_file")"; then UPGRADE_READ_TRANSIENT=true; fi
  code="$(sed -nE 's/^ERROR: \(([A-Za-z][A-Za-z0-9]{0,63})\).*/\1/p' "$error_file" | head -n 1)"
  printf '%s' "$step"
  [ -z "$code" ] || printf ': %s' "$code"
  printf '\n'
}

upgrade_read_cluster() {
  local response error_file
  UPGRADE_READ_TRANSIENT=false
  error_file="$(mktemp)" || return 1
  response="$(az aksarc show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>"$error_file")" || {
    upgrade_read_error "cluster read failed" "$error_file"; rm -f "$error_file"; return 1
  }
  rm -f "$error_file"
  UPGRADE_CLUSTER="$(tier_b_site_normalise_json <<<"$response" 2>/dev/null)" || {
    echo "cluster read failed"; return 1
  }
  jq -e '
    def version: type == "string" and test("^[0-9]+\\.[0-9]+\\.[0-9]+$");
    (.properties.kubernetesVersion // .kubernetesVersion | version)
  ' <<<"$UPGRADE_CLUSTER" >/dev/null 2>&1 || {
    echo "control plane version invalid"; return 1
  }
  error_file="$(mktemp)" || return 1
  response="$(az aksarc nodepool list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" -o json --only-show-errors 2>"$error_file")" || {
    upgrade_read_error "node pool read failed" "$error_file"; rm -f "$error_file"; return 1
  }
  rm -f "$error_file"
  UPGRADE_POOLS="$(tier_b_site_normalise_json <<<"$response" 2>/dev/null)" || {
    echo "node pool read failed"; return 1
  }
  UPGRADE_POOLS="$(jq 'if type == "object" then .value else . end' <<<"$UPGRADE_POOLS")"
  jq -e '
    def version: . == null or (type == "string" and test("^[0-9]+\\.[0-9]+\\.[0-9]+$"));
    type == "array" and length > 0 and
    all(.[]; type == "object" and
      (if .properties.kubernetesVersion != null then .properties.kubernetesVersion
       else .kubernetesVersion end | version))
  ' <<<"$UPGRADE_POOLS" >/dev/null 2>&1 || {
    echo "node pool version invalid"; return 1
  }
}

upgrade_table() {
  local offered="${1:-}" version
  {
    jq -r '["Control plane", (.properties.kubernetesVersion // .kubernetesVersion),
      (.properties.provisioningState // .provisioningState // "unknown")] | @tsv' <<<"$UPGRADE_CLUSTER"
    jq -r --arg version "$(jq -r '.properties.kubernetesVersion // .kubernetesVersion' <<<"$UPGRADE_CLUSTER")" \
      '.[] | [("Node pool " + (if (.name | type) == "string" and
      (.name | test("^[A-Za-z0-9-]{1,63}$")) then .name else "unknown" end)),
      (.properties.kubernetesVersion // .kubernetesVersion // ($version + " (inherited)")),
      (.properties.provisioningState // .provisioningState // "unknown")] | @tsv' <<<"$UPGRADE_POOLS"
    [ -z "$offered" ] || while IFS= read -r version; do
      printf 'Offered\t%s\t-\n' "$version"
    done <<<"$offered"
  } | awk -F '\t' 'BEGIN { OFS="\t" } {
    if ($3 !~ /^[A-Za-z][A-Za-z0-9]{0,63}$/) $3="unknown"; print
  }' | cp_table "Resource" "Kubernetes version" "Provisioning state"
}

upgrade_report_final() {
  local connection flux rows
  connection="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query connectivityStatus -o tsv --only-show-errors 2>/dev/null || true)"
  case "$connection" in Connected|Connecting|Disconnected|Offline|Expired) ;; *) connection=unknown ;; esac
  UPGRADE_CONNECTION="$connection"
  printf 'Arc connection: %s\n' "$connection"
  flux="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null || echo '[]')"
  rows="$(jq -r '.[] | [
    (if (.name | type) == "string" and (.name | test("^[A-Za-z0-9-]{1,63}$"))
      then .name else "unknown" end),
    (if .complianceState == "Compliant" or .complianceState == "NonCompliant" or
      .complianceState == "Pending" then .complianceState else "unknown" end)] | @tsv' \
    <<<"$flux" 2>/dev/null || true)"
  printf '%s\n' "$rows" | cp_table "Flux configuration" "Compliance"
  if [ "${1:-}" = failure ] || [ "$connection" != Connected ]; then
    rows="$(jq '
      def safe: if type == "string" and test("^[A-Za-z0-9._/-]{1,63}$")
        then . else "unknown" end;
      [.[] | {name: (.name | safe), statuses: [
        .statuses[]? | {kind: (.kind | safe), namespace: (.namespace | safe),
          name: (.name | safe), complianceState: (.complianceState | safe),
          statusConditions: [.statusConditions[]? | {type: (.type | safe),
            status: (.status | safe), reason: (.reason | safe)}]}
      ]}]
    ' \
      <<<"$flux" 2>/dev/null | tier_b_flux_object_rows || true)"
    [ -z "$rows" ] || printf '%s\n' "$rows" |
      cp_table "Flux configuration" "Object not compliant" "Compliance" "Condition"
    jq -r '[.. | objects | .code? | strings |
      select(test("^[A-Za-z][A-Za-z0-9]{0,63}$"))] | unique[]' \
      < <(printf '%s\n%s\n' "$UPGRADE_CLUSTER" "$UPGRADE_POOLS") 2>/dev/null | while IFS= read -r code; do
        printf 'Error code: %s\n' "$code"
      done
  fi
}

upgrade_refresh_proxy() {
  local kubeconfig="${UPGRADE_TEMP_DIR:-}/kubeconfig"
  if [ -n "${UPGRADE_TEMP_DIR:-}" ] && [ -n "${TIER_B_SITE_PROXY_PID:-}" ] &&
    { ! kill -0 "$TIER_B_SITE_PROXY_PID" 2>/dev/null ||
      (( SECONDS - ${UPGRADE_PROXY_STARTED:-0} >= 2100 )); }; then
    tier_b_site_stop_proxy
    rm -f -- "$kubeconfig"
    tier_b_site_start_proxy "$kubeconfig" "$UPGRADE_TEMP_DIR/proxy.log" >/dev/null 2>&1 || true
    UPGRADE_PROXY_STARTED=$SECONDS
  fi
}

upgrade_node_signal() {
  local kubeconfig="${UPGRADE_TEMP_DIR:-}/kubeconfig" nodes
  [ -n "${UPGRADE_TEMP_DIR:-}" ] && [ -f "$kubeconfig" ] || return 1
  nodes="$(KUBECONFIG="$kubeconfig" kubectl --request-timeout=5s get nodes -o json 2>/dev/null)" || return 1
  jq -ce '
    if (.items | type) != "array" then error("invalid nodes") else
      [.items[] | [
        (.metadata.name // ""),
        (.status.nodeInfo.kubeletVersion // ""),
        ([.status.conditions[]? | select(.type == "Ready") | .status] | first // "Unknown")
      ]] | sort_by(.[0])
    end
  ' <<<"$nodes" 2>/dev/null
}

upgrade_cleanup() {
  tier_b_site_stop_proxy || true
  [ -z "${UPGRADE_TEMP_DIR:-}" ] || rm -rf -- "$UPGRADE_TEMP_DIR"
}

upgrade_progress() {
  local state token nodes
  if ! upgrade_read_cluster >/dev/null; then
    if [ "${UPGRADE_READ_TRANSIENT:-false}" = true ]; then
      printf '%s\n' "${UPGRADE_PROGRESS_TOKEN:-}"
      return 1
    fi
    return 2
  fi
  state="$(jq -r '.properties.provisioningState // .provisioningState // "unknown"' <<<"$UPGRADE_CLUSTER")"
  upgrade_refresh_proxy
  if nodes="$(upgrade_node_signal)"; then
    UPGRADE_NODE_SIGNAL="$nodes"
  fi
  token="$(jq -cn --arg state "$state" --argjson cluster "$UPGRADE_CLUSTER" --argjson pools "$UPGRADE_POOLS" \
    --argjson nodes "${UPGRADE_NODE_SIGNAL:-null}" '
    [$state, ($cluster.properties.kubernetesVersion // $cluster.kubernetesVersion),
     ([$pools[] | [(.name // ""), (.properties.kubernetesVersion // .kubernetesVersion // ""),
       (.properties.provisioningState // .provisioningState // "")]] | sort_by(.[0])), $nodes]'
  )"
  UPGRADE_PROGRESS_TOKEN="$token"
  printf '%s\n' "$token"
  case "${state,,}" in
    failed|canceled|cancelled) return 0 ;;
    updating|upgrading|creating) return 1 ;;
    succeeded) ;;
    *) return 1 ;;
  esac
  if jq -e 'any(.[]; ((.properties.provisioningState // .provisioningState // "") | ascii_downcase)
    | . == "failed" or . == "canceled" or . == "cancelled")' <<<"$UPGRADE_POOLS" >/dev/null; then
    return 0
  fi
  if jq -e 'any(.[]; ((.properties.provisioningState // .provisioningState // "") | ascii_downcase)
    | . == "updating" or . == "upgrading" or . == "creating")' <<<"$UPGRADE_POOLS" >/dev/null; then
    return 1
  fi
  jq -e 'all(.[]; ((.properties.provisioningState // .provisioningState // "") | ascii_downcase)
    == "succeeded")' <<<"$UPGRADE_POOLS" >/dev/null
}

main() {
  if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || ! cp_run_id_ok "$1"; then
    echo "Usage: ./deploy.sh tier-b-k8s-upgrade <run> [<version>]"
    return 1
  fi
  if [ "$#" -eq 2 ] && [[ ! "$2" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Invalid Kubernetes version."
    return 1
  fi
  cp_init || return 1
  cp_deadline 110 || return 1
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$1")"
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$1")"
  tier_b_site_install_extensions >/dev/null 2>&1 || { echo "Azure extensions are unavailable."; return 1; }
  [ "$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" = succeeded ] || {
    echo "The Tier B site stack must have succeeded."
    return 1
  }
  az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    -o json --only-show-errors >/dev/null 2>&1 || {
    echo "The connected cluster could not be read."
    return 1
  }
  local response offered current target state wait_status
  upgrade_read_cluster || { echo "The cluster versions could not be read."; return 1; }
  current="$(jq -r '.properties.kubernetesVersion // .kubernetesVersion' <<<"$UPGRADE_CLUSTER")"
  state="$(jq -r '.properties.provisioningState // .provisioningState // "unknown"' <<<"$UPGRADE_CLUSTER")"
  target="${2:-}"
  if [ "${state,,}" = updating ]; then
    echo "Resuming the Kubernetes upgrade already in progress."
  else
  response="$(az aksarc get-upgrades --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>/dev/null)" || { echo "The offered upgrades could not be read."; return 1; }
  response="$(tier_b_site_normalise_json <<<"$response" 2>/dev/null)" || return 1
  offered="$(jq -er '
    (.controlPlaneProfile.upgrades // .properties.controlPlaneProfile.upgrades) |
    if type != "array" or any(.[]; (.kubernetesVersion | type) != "string" or
      (.kubernetesVersion | test("^[0-9]+\\.[0-9]+\\.[0-9]+$") | not))
    then error("invalid versions") else .[].kubernetesVersion end
  ' <<<"$response" 2>/dev/null)" || {
    # jq -e returns 4 for an empty list.
    if jq -e '(.controlPlaneProfile.upgrades // .properties.controlPlaneProfile.upgrades) == []' \
      <<<"$response" >/dev/null 2>&1; then offered=""; else
      echo "The offered upgrades are invalid."; return 1
    fi
  }
  upgrade_table "$offered"
  if [ -n "$target" ]; then
    grep -Fxq -- "$target" <<<"$offered" || { echo "The requested version is not offered."; return 1; }
  else
    target="$(jq -nr --arg current "$current" --arg offered "$offered" '
      ($current | split(".") | map(tonumber)) as $c |
      [$offered | split("\n")[] | select(length > 0) | {text: ., parts: (split(".") | map(tonumber))}] |
      ([.[] | select(.parts[0] == $c[0] and .parts[1] == ($c[1] + 1))] |
        sort_by(.parts) | .[0].text // empty) //
      ([.[] | select(.parts[0] == $c[0] and .parts[1] == $c[1] and .parts[2] > $c[2])] |
        sort_by(.parts) | .[-1].text // empty)
    ' 2>/dev/null)"
  fi
  [ -n "$target" ] || { echo "No upgrade is offered for the cluster."; return 0; }
  [ "$(cp_remaining)" -gt 0 ] || { echo "The upgrade deadline has elapsed."; return 75; }
  printf 'Upgrade target: %s\n' "$target"
  if ! az aksarc upgrade --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --kubernetes-version "$target" --yes --no-wait -o none --only-show-errors >/dev/null 2>&1; then
    echo "The upgrade could not be started."
    upgrade_table
    upgrade_report_final failure
    return 1
  fi
  fi
  UPGRADE_TEMP_DIR="$(mktemp -d)" || return 1
  trap upgrade_cleanup EXIT
  tier_b_site_start_proxy "$UPGRADE_TEMP_DIR/kubeconfig" "$UPGRADE_TEMP_DIR/proxy.log" >/dev/null 2>&1 || true
  UPGRADE_PROXY_STARTED=$SECONDS
  wait_status=0
  cp_wait_progress "Kubernetes upgrade" "${CP_UPGRADE_STALL_SECONDS:-3600}" upgrade_progress || wait_status=$?
  if [ "$wait_status" -ne 0 ]; then
    echo "The Kubernetes upgrade did not finish."
    upgrade_report_final failure
    return "$wait_status"
  fi
  if ! upgrade_read_cluster; then
    echo "The final cluster versions could not be read."
    upgrade_report_final failure
    return 1
  fi
  state="$(jq -r '.properties.provisioningState // .provisioningState // "unknown"' <<<"$UPGRADE_CLUSTER")"
  [ -n "$target" ] || target="$(jq -r '.properties.kubernetesVersion // .kubernetesVersion' <<<"$UPGRADE_CLUSTER")"
  upgrade_table
  if [ "$state" != Succeeded ] ||
    ! jq -e --arg v "$target" '(.properties.kubernetesVersion // .kubernetesVersion) == $v' <<<"$UPGRADE_CLUSTER" >/dev/null ||
    ! jq -e --arg v "$target" 'all(.[];
      (.properties.kubernetesVersion // .kubernetesVersion // $v) == $v and
      (.properties.provisioningState // .provisioningState) == "Succeeded")' \
      <<<"$UPGRADE_POOLS" >/dev/null; then
    upgrade_report_final failure
    return 1
  fi
  upgrade_report_final
  [ "$UPGRADE_CONNECTION" = Connected ]
}

main "$@"
