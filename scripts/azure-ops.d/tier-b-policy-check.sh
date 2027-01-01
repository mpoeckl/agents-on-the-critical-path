#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-policy-check <run>
# Checks the stable Azure Policy extension and its Gatekeeper admission on the Tier B cluster.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

TIER_B_SITE_TEMP_DIR=""
# shellcheck disable=SC2034
TIER_B_SITE_PROXY_PID=""
POLICY_SCOPE=""
POLICY_ASSIGNMENT=""
POLICY_ASSIGNMENT_URL=""
POLICY_ASSIGNMENT_STARTED=false
POLICY_ASSIGNMENT_REMOVED="Not run"
POLICY_LEASE_UNTIL=""
POLICY_LEASE_OWNER="agents-on-the-critical-path/tier-b-policy-check"
POLICY_OFFERED="Unavailable"
POLICY_VERSION="Unknown"
POLICY_STATE="Unknown"
POLICY_PODS="Not run"
POLICY_CONSTRAINT="Not run"
POLICY_PROBE_BASELINE="Not run"
POLICY_PROBE="Not run"
POLICY_KIND="K8sAzureV2ContainerAllowedImages"
POLICY_CONSTRAINT_NAME=""
POLICY_DEFINITION="/providers/Microsoft.Authorization/policyDefinitions/febd0533-8e55-448f-b837-bd0e06f16469"

policy_error_code() {
  local error
  error="$(grep -oE '"code"[[:space:]]*:[[:space:]]*"[A-Za-z][A-Za-z0-9_.-]{0,79}"' "$1" |
    head -n 1 | sed -E 's/.*"([A-Za-z][A-Za-z0-9_.-]{0,79})"$/\1/' || true)"
  if [ -z "$error" ]; then
    error="$(grep -oE '\([A-Za-z][A-Za-z0-9_.-]{0,79}\)' "$1" | head -n 1 | tr -d '()' || true)"
  fi
  printf '%s' "${error:-Unknown}"
}

policy_assignment_lease_status() {
  local now
  now="$(date -u +%s)" || return 1
  jq -er --argjson now "$now" --arg owner "$POLICY_LEASE_OWNER" '
    (.properties.metadata // null) as $metadata |
    if ($metadata | type) != "object" or $metadata["cp-owner"] != $owner then
      "unattributed"
    elif .properties.displayName != "Tier B approved-registry check" or
      .properties.policyDefinitionId !=
        "/providers/Microsoft.Authorization/policyDefinitions/febd0533-8e55-448f-b837-bd0e06f16469" then
      "invalid"
    elif (($metadata["cp-run"] | type) != "string") or
      (($metadata["cp-run"] | test("^r[0-9a-f]{6}$")) | not) or
      (($metadata["cp-lease-until"] | type) != "string") or
      (($metadata["cp-lease-until"] |
        test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")) | not) then
      "invalid"
    else
      try (
        ($metadata["cp-lease-until"] | fromdateiso8601) as $expiry |
        if ($expiry | todateiso8601) != $metadata["cp-lease-until"] then "invalid"
        elif $expiry <= $now then "expired"
        else "live" end
      ) catch "invalid"
    end
  ' <<<"$1"
}

policy_assignment_leases() {
  local assignments item status name lease_run url failed=0 page_json next_link current error code
  local collection_url seen_pages=$'\n' page_count=0 completed=false
  collection_url="https://management.azure.com${POLICY_SCOPE}/providers/Microsoft.Authorization/policyAssignments?api-version=2023-04-01"
  assignments='[]'
  url="$collection_url"
  while (( page_count < 1000 )); do
    page_json="$(az rest --method get --url "$url" --only-show-errors -o json 2>/dev/null)" || {
      echo "Existing policy assignment leases could not be checked."
      return 1
    }
    jq -e 'type == "object" and (.value | type == "array") and
      ((.nextLink == null) or (.nextLink | type == "string"))' \
      <<<"$page_json" >/dev/null 2>&1 || {
      echo "Existing policy assignment leases could not be checked."
      return 1
    }
    assignments="$(jq -cn --argjson all "$assignments" --argjson page "$page_json" \
      '$all + ($page.value)')" || return 1
    next_link="$(jq -r '.nextLink // empty' <<<"$page_json")"
    if [ -z "$next_link" ]; then
      completed=true
      break
    fi
    if [[ "$next_link" != "$collection_url&"* ]] ||
      [[ "$next_link" == *$'\n'* || "$next_link" == *$'\r'* || "$next_link" == *'#'* ]] ||
      [[ "$seen_pages" == *$'\n'"$next_link"$'\n'* ]]; then
      echo "Policy assignment pagination was invalid; the check is being skipped."
      return 1
    fi
    seen_pages+="$next_link"$'\n'
    url="$next_link"
    page_count=$((page_count + 1))
  done
  if [ "$completed" != true ]; then
    echo "Policy assignment pagination exceeded its safety limit; the check is being skipped."
    return 1
  fi
  while IFS= read -r item; do
    status="$(policy_assignment_lease_status "$item")" || {
      echo "A policy assignment lease could not be validated; skipping the check."
      return 1
    }
    name="$(jq -r '.name // ""' <<<"$item")"
    if [ "$status" = unattributed ]; then
      [[ "$name" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || name=unknown
      printf 'Unattributed policy assignment %s: review manually.\n' "$name"
      continue
    fi
    lease_run="$(jq -r '.properties.metadata["cp-run"] // ""' <<<"$item")"
    if [ "$status" = invalid ]; then
      printf 'Policy assignment for run %s has an invalid lease; skipping.\n' \
        "${lease_run//[^A-Za-z0-9._-]/?}"
      failed=1
      continue
    fi
    if ! [[ "$name" =~ ^cp-policy-${lease_run}-[0-9a-f]{6}$ ]] ||
      [ "$(jq -r '.id // ""' <<<"$item")" != \
        "${POLICY_SCOPE}/providers/Microsoft.Authorization/policyAssignments/${name}" ]; then
      printf 'Policy assignment for run %s has invalid resource metadata; skipping.\n' "$lease_run"
      failed=1
      continue
    fi
    if [ "$status" = live ] && [ "$lease_run" != "$CP_RUN_ID" ]; then
        printf 'Policy assignment for run %s has a live lease; skipping.\n' "$lease_run"
        failed=1
        continue
    fi
    url="https://management.azure.com${POLICY_SCOPE}/providers/Microsoft.Authorization/policyAssignments/${name}?api-version=2023-04-01"
    if ! current="$(cp_capture_output az rest --method get --url "$url" --only-show-errors -o json)"; then
      if cp_is_not_found "$current"; then continue; fi
      echo "Policy assignment ownership could not be checked; skipping."
      failed=1
      continue
    fi
    if ! jq -e --argjson original "$item" '
      .id == $original.id and .name == $original.name and
      .properties.metadata == $original.properties.metadata and
      .properties.displayName == $original.properties.displayName and
      .properties.policyDefinitionId == $original.properties.policyDefinitionId
    ' <<<"$current" >/dev/null 2>&1; then
      echo "Policy assignment ownership changed; it was not removed."
      failed=1
      continue
    fi
    if ! error="$(az rest --method delete --url "$url" --only-show-errors 2>&1)"; then
      if cp_is_not_found "$error"; then continue; fi
      code="$(policy_error_code <(printf '%s\n' "$error"))"
      printf 'Policy assignment removal failed: %s.\n' "$code"
      failed=1
    fi
  done < <(jq -c '.[]' <<<"$assignments")
  [ "$failed" -eq 0 ]
}

policy_cleanup_assignment() {
  local assignment error ownership
  error="$TIER_B_SITE_TEMP_DIR/assignment-read.out"
  if assignment="$(az rest --method get --url "$POLICY_ASSIGNMENT_URL" \
    --only-show-errors -o json 2>"$error")"; then
    ownership="$(jq -r --arg run "$CP_RUN_ID" --arg until "$POLICY_LEASE_UNTIL" \
      --arg owner "$POLICY_LEASE_OWNER" '
      if .properties.metadata["cp-run"] == $run and
        .properties.metadata["cp-lease-until"] == $until and
        .properties.metadata["cp-owner"] == $owner and
        .properties.displayName == "Tier B approved-registry check" and
        .properties.policyDefinitionId ==
          "/providers/Microsoft.Authorization/policyDefinitions/febd0533-8e55-448f-b837-bd0e06f16469"
      then "owned" else "other" end
    ' <<<"$assignment" 2>/dev/null)" || ownership=invalid
    if [ "$ownership" != owned ]; then
      POLICY_ASSIGNMENT_REMOVED=No
      echo "The policy assignment ownership changed; it was not removed."
      return 1
    fi
    if az rest --method delete --url "$POLICY_ASSIGNMENT_URL" \
      --only-show-errors >"$TIER_B_SITE_TEMP_DIR/assignment-delete.out" 2>&1; then
      POLICY_ASSIGNMENT_REMOVED=Yes
      return 0
    fi
    POLICY_ASSIGNMENT_REMOVED=No
    printf 'Policy assignment removal failed: %s.\n' \
      "$(policy_error_code "$TIER_B_SITE_TEMP_DIR/assignment-delete.out")"
    return 1
  fi
  if cp_is_not_found "$(<"$error")"; then
    POLICY_ASSIGNMENT_REMOVED=Yes
    return 0
  fi
  POLICY_ASSIGNMENT_REMOVED=No
  echo "The policy assignment state could not be checked; it was not removed."
  return 1
}

policy_probe_webhook() {
  sed -nE 's/.*admission webhook "([a-z0-9.-]+)" denied the request.*/\1/p' "$1" | head -n 1
}

policy_extension_show() {
  az k8s-extension show --cluster-name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --cluster-type connectedClusters --name azurepolicy -o json --only-show-errors 2>/dev/null
}

policy_pods() {
  KUBECONFIG="$TIER_B_SITE_TEMP_DIR/kubeconfig" kubectl get pods -A -o json 2>/dev/null
}

policy_pods_ready() {
  policy_pods | jq -e '
    [.items[]? | select((.metadata.namespace == "kube-system" and
      (.metadata.name | startswith("azure-policy"))) or
      (.metadata.namespace == "gatekeeper-system" and
      (.metadata.name | startswith("gatekeeper"))))] as $pods |
    ([$pods[] | select(.metadata.namespace == "kube-system")] | length > 0) and
    ([$pods[] | select(.metadata.namespace == "gatekeeper-system")] | length > 0) and
    all($pods[]; .metadata.deletionTimestamp == null and .status.phase == "Running" and
      any(.status.conditions[]?; .type == "Ready" and .status == "True"))
  ' >/dev/null 2>&1
}

policy_pods_gone() {
  policy_pods | jq -e '
    [.items[]? | select((.metadata.namespace == "kube-system" and
      (.metadata.name | startswith("azure-policy"))) or
      (.metadata.namespace == "gatekeeper-system" and
      (.metadata.name | startswith("gatekeeper"))))] | length == 0
  ' >/dev/null 2>&1
}

policy_delete_extension() {
  tier_b_site_delete_policy_extension &&
    cp_wait "policy extension pod removal" 300 policy_pods_gone || return 1
  echo "policy-extension removed"
}

policy_extension_ready() {
  local extension state
  extension="$(policy_extension_show)" || return 1
  state="$(jq -r '.provisioningState // "Unknown"' <<<"$extension")"
  case "$state" in
    Succeeded)
      POLICY_STATE=Succeeded
      POLICY_VERSION="$(jq -r '(.currentVersion // .version // "Unknown") | if test("^[0-9A-Za-z.+-]{1,40}$") then . else "Unknown" end' <<<"$extension")"
      policy_pods_ready && { POLICY_PODS=Yes; return 0; }
      ;;
    Failed|Canceled) POLICY_STATE="$state"; return 2 ;;
  esac
  return 1
}

policy_wait_extension() {
  local stop=$((SECONDS + 1200)) result
  while (( SECONDS < stop )) && (( $(cp_remaining) > 0 )); do
    result=0
    policy_extension_ready || result=$?
    [ "$result" -ne 0 ] || return 0
    [ "$result" -ne 2 ] || return 1
    cp_sleep 15
  done
  return 1
}

policy_constraint_ready() {
  local constraints
  tier_b_site_renew_proxy "$TIER_B_SITE_TEMP_DIR/kubeconfig" "$TIER_B_SITE_TEMP_DIR/proxy.log" ||
    return 1
  constraints="$(KUBECONFIG="$TIER_B_SITE_TEMP_DIR/kubeconfig" kubectl get \
    k8sazurev2containerallowedimages.constraints.gatekeeper.sh -o json 2>/dev/null)" || return 1
  POLICY_CONSTRAINT_NAME="$(jq -er --arg assignment "$POLICY_SCOPE/providers/Microsoft.Authorization/policyAssignments/$POLICY_ASSIGNMENT" '
    [.items[]? | select((.metadata.annotations["azure-policy-assignment-id"] // "" | ascii_downcase)
      == ($assignment | ascii_downcase)) | .metadata.name |
      select(type == "string" and test("^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$"))] |
    if length == 1 then .[0] else empty end
  ' <<<"$constraints" 2>/dev/null)" || return 1
}

policy_on_exit() {
  local status=$?
  trap - EXIT INT TERM
  if [ "$POLICY_ASSIGNMENT_STARTED" = true ]; then
    policy_cleanup_assignment || status=1
  fi
  tier_b_site_stop_proxy || true
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || rm -rf -- "$TIER_B_SITE_TEMP_DIR"
  printf '%s\t%s\n' "offered versions" "$POLICY_OFFERED" "installed version" "$POLICY_VERSION" \
    "extension state" "$POLICY_STATE" "pods ready" "$POLICY_PODS" \
    "constraint present" "$POLICY_CONSTRAINT" "probe admitted without constraint" "$POLICY_PROBE_BASELINE" \
    "probe denied by Gatekeeper" "$POLICY_PROBE" \
    "assignment removed" "$POLICY_ASSIGNMENT_REMOVED" | cp_table "Check" "Result"
  exit "$status"
}

main() {
  trap policy_on_exit EXIT
  trap 'exit 1' INT TERM
  if [ "$#" -ne 1 ] || ! cp_run_id_ok "$1"; then
    echo "Usage: ./deploy.sh tier-b-policy-check <run>"
    return 1
  fi
  local policy_started_at max_minutes
  max_minutes="${CP_MAX_MINUTES:-60}"
  if ! [[ "$max_minutes" =~ ^[0-9]{1,6}$ ]] || (( 10#$max_minutes < 1 )); then
    echo "CP_MAX_MINUTES must be a positive number for policy assignment leases."
    return 1
  fi
  CP_MAX_MINUTES="$max_minutes"
  export CP_MAX_MINUTES
  policy_started_at="$(date -u +%s)" || return 1
  cp_init || return 1
  cp_deadline 60 || return 1
  POLICY_LEASE_UNTIL="$(date -u -d "@$((policy_started_at + 10#$max_minutes * 60 + 1800))" \
    +%Y-%m-%dT%H:%M:%SZ)" || return 1
  CP_RUN_ID="$1"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$1")"
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$1")"
  tier_b_site_install_extensions || return 1
  [ "$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" = succeeded ] || {
    echo "The Tier B site stack must have succeeded."
    return 1
  }
  local cluster subscription facts offered extension state release version images image regex parameters error probe webhook registry definition definition_facts
  subscription="$(az account show --query id -o tsv --only-show-errors 2>/dev/null)" || return 1
  [[ "$subscription" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  POLICY_SCOPE="/subscriptions/$subscription/resourceGroups/$RG_SITE/providers/Microsoft.Kubernetes/connectedClusters/$TIER_B_SITE_CLUSTER"
  policy_assignment_leases || return 1
  cluster="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>/dev/null)" || return 1
  facts="$(jq -r '[.kind, .distribution, .distributionVersion, .infrastructure,
    .kubernetesVersion, .agentVersion] | map(if type == "string" and
      test("^[a-zA-Z0-9._+-]{1,60}$") then . else "-" end) | @tsv' <<<"$cluster")" || return 1
  printf '%s\n' "$facts" | cp_table "Cluster kind" "Distribution" "Distribution version" \
    "Infrastructure" "Kubernetes version" "Agent version"
  offered="$(tier_b_site_cluster_extension_versions microsoft.policyinsights || true)"
  [ -z "$offered" ] || POLICY_OFFERED="$(paste -sd ',' <<<"$offered")"
  TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TIER_B_SITE_TEMP_DIR"
  tier_b_site_connect_cluster || return 1
  if ! extension="$(policy_extension_show)"; then
    tier_b_site_policy_extension_absent || {
      echo "The policy extension state could not be read."
      return 1
    }
    extension='{}'
  fi
  state="$(jq -r '.provisioningState // "Absent"' <<<"$extension" 2>/dev/null || echo Unknown)"
  case "$state" in
    Failed|Canceled) policy_delete_extension || return 1; state=Absent ;;
    Succeeded) ;;
    Absent) ;;
    *) echo "The existing policy extension is not in a final state."; return 1 ;;
  esac
  if [ "$state" = Absent ]; then
    if ! az k8s-extension create --cluster-name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
      --cluster-type connectedClusters --name azurepolicy --extension-type microsoft.policyinsights \
      --release-train stable --auto-upgrade-minor-version true --no-wait \
      --only-show-errors -o none >/dev/null 2>&1; then
      echo "Policy extension creation failed."
      state=0
      tier_b_site_policy_extension_absent || state=$?
      if [ "$state" -eq 1 ]; then
        policy_delete_extension || echo "Policy extension removal is incomplete."
      elif [ "$state" -eq 2 ]; then
        echo "The policy extension state could not be read."
      fi
      return 1
    fi
  fi
  if ! policy_wait_extension; then
    extension="$(policy_extension_show || echo '{}')"
    POLICY_STATE="$(jq -r '(.provisioningState // "Unknown") | if test("^[A-Za-z]{1,30}$") then . else "Unknown" end' <<<"$extension")"
    error="$(jq -r '(.error.code // .statuses[0].code // "Unknown") | if type == "string" and test("^[A-Za-z0-9_.-]{1,80}$") then . else "Unknown" end' <<<"$extension")"
    printf 'Policy extension state: %s; error code: %s; message: <masked>\n' "$POLICY_STATE" "$error"
    policy_delete_extension || echo "Policy extension removal is incomplete."
    return 1
  fi
  release="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.release.value -o json --only-show-errors 2>/dev/null)" || return 1
  version="$(jq -er '.releaseArtefact.tag | strings | select(length > 0)' <<<"$release")" || return 1
  cp_release_version_valid "$version" || return 1
  registry="$(cp_stack_output cp-platform "$RG_PLATFORM" registryLoginServer 2>/dev/null |
    jq -er 'strings | select(test("^[a-z0-9-]+\\.azurecr\\.io$"))')" || return 1
  images="$(cp_release_read "$version" images 2>/dev/null)" || {
    echo "The release summary is unavailable."
    return 1
  }
  jq -e --arg version "$version" --arg registry "$registry" '
    .version == $version and (.images | type == "object" and length > 1) and
    all(.images | to_entries[]; . as $entry |
      ($entry.key | test("^[a-z0-9-]+$")) and
      ($entry.value | type == "string" and
        startswith($registry + "/" + $entry.key + "@sha256:") and
        test("@sha256:[0-9a-f]{64}$")))
  ' <<<"$images" >/dev/null 2>&1 || {
    echo "The release image summary is invalid."
    return 1
  }
  image="$(jq -er '.images["tier-a-tests"] | strings | select(test("^[a-z0-9-]+\\.azurecr\\.io/tier-a-tests@sha256:[0-9a-f]{64}$"))' <<<"$images")" || return 1
  regex="$(jq -er --arg probe "$image" '[.images | to_entries[] | .value | select(. != $probe)
    | select(test("^[a-z0-9-]+\\.azurecr\\.io/[a-z0-9-]+@sha256:[0-9a-f]{64}$"))
    | split(".") | join("\\.") ] | unique | select(length > 0) | "^(" + join("|") + ")$"' <<<"$images")" || return 1
  parameters="$(jq -cn --arg regex "$regex" '{effect:{value:"deny"},namespaces:{value:["tier-a-tests"]},
    allowedContainerImagesRegex:{value:$regex}}')"
  if definition="$(az rest --method get \
    --url "https://management.azure.com${POLICY_DEFINITION}?api-version=2023-04-01" \
    --only-show-errors 2>/dev/null)"; then
    definition_facts="$(jq -r '[.properties.mode, .properties.version] |
      map(if type == "string" and test("^[A-Za-z0-9.+-]{1,40}$") then . else "Unknown" end) | @tsv' \
      <<<"$definition" 2>/dev/null)" || definition_facts=$'Unknown\tUnknown'
    printf 'Yes\t%s\n' "$definition_facts" | cp_table "Definition found" "Mode" "Version"
  else
    printf 'No\tUnknown\tUnknown\n' | cp_table "Definition found" "Mode" "Version"
    echo "The built-in policy definition could not be found."
    return 1
  fi
  probe="$(jq -cn --arg image "$image" '{apiVersion:"v1",kind:"Pod",metadata:{name:"policy-admission-probe",namespace:"tier-a-tests"},
    spec:{automountServiceAccountToken:false,restartPolicy:"Never",
      securityContext:{runAsNonRoot:true,runAsUser:10001,seccompProfile:{type:"RuntimeDefault"}},
      containers:[{name:"probe",image:$image,resources:{requests:{cpu:"10m",memory:"16Mi"},limits:{cpu:"100m",memory:"64Mi"}},
        securityContext:{allowPrivilegeEscalation:false,capabilities:{drop:["ALL"]},
          readOnlyRootFilesystem:true,runAsNonRoot:true,runAsUser:10001}}]}}')"
  if ! printf '%s' "$probe" | KUBECONFIG="$TIER_B_SITE_TEMP_DIR/kubeconfig" kubectl create \
    --dry-run=server -f - >"$TIER_B_SITE_TEMP_DIR/probe.out" 2>&1; then
    POLICY_PROBE_BASELINE=No
    webhook="$(policy_probe_webhook "$TIER_B_SITE_TEMP_DIR/probe.out")"
    printf 'The probe is refused before the policy assignment; webhook: %s.\n' "${webhook:-Unknown}"
    return 1
  fi
  POLICY_PROBE_BASELINE=Yes
  POLICY_ASSIGNMENT="cp-policy-${CP_RUN_ID}-$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  POLICY_ASSIGNMENT_URL="https://management.azure.com${POLICY_SCOPE}/providers/Microsoft.Authorization/policyAssignments/${POLICY_ASSIGNMENT}?api-version=2023-04-01"
  (umask 077; jq -cn --arg definition "$POLICY_DEFINITION" --argjson parameters "$parameters" \
    --arg run "$CP_RUN_ID" --arg lease_until "$POLICY_LEASE_UNTIL" \
    --arg owner "$POLICY_LEASE_OWNER" \
    '{properties:{displayName:"Tier B approved-registry check",policyDefinitionId:$definition,
      parameters:$parameters,metadata:{"cp-run":$run,"cp-lease-until":$lease_until,
        "cp-owner":$owner}}}' \
    >"$TIER_B_SITE_TEMP_DIR/assignment.json")
  POLICY_ASSIGNMENT_STARTED=true
  if ! az rest --method put --url "$POLICY_ASSIGNMENT_URL" \
    --body "@$TIER_B_SITE_TEMP_DIR/assignment.json" --only-show-errors \
    >"$TIER_B_SITE_TEMP_DIR/assignment.out" 2>&1; then
    error="$(policy_error_code "$TIER_B_SITE_TEMP_DIR/assignment.out")"
    printf 'Policy assignment creation refused; error code: %s.\n' "$error"
    return 1
  fi
  cp_wait "policy constraint" 1800 policy_constraint_ready || return 1
  POLICY_CONSTRAINT=Yes
  if printf '%s' "$probe" | KUBECONFIG="$TIER_B_SITE_TEMP_DIR/kubeconfig" kubectl create \
    --dry-run=server -f - >"$TIER_B_SITE_TEMP_DIR/probe.out" 2>&1; then
    echo "Webhook: none; constraint kind: none; admitted"
    POLICY_PROBE=No
    return 1
  fi
  webhook="$(policy_probe_webhook "$TIER_B_SITE_TEMP_DIR/probe.out")"
  if [ "$webhook" = validation.gatekeeper.sh ] &&
    grep -Fq "[$POLICY_CONSTRAINT_NAME]" "$TIER_B_SITE_TEMP_DIR/probe.out"; then
    printf 'Webhook: %s; constraint kind: %s; denied\n' "$webhook" "$POLICY_KIND"
    POLICY_PROBE=Yes
    return 0
  fi
  if [[ "$webhook" = *kyverno* ]]; then
    printf 'Webhook: %s; constraint kind: none; denied\n' "$webhook"
    echo "Kyverno denied the probe; Gatekeeper denial not observed."
  else
    printf 'Webhook: %s; constraint kind: none; denied\n' "${webhook:-Unknown}"
    echo "Gatekeeper denial by the assigned constraint was not observed."
  fi
  POLICY_PROBE=No
  return 1
}

main "$@" 2>&1 | cp_sanitise
