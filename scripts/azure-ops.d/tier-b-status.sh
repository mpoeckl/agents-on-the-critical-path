#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-status <run>
# Reports the LocalBox deployment progress and host state without exposing logs or credentials.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

tier_b_safe_field() {
  jq -Rr 'if test("^[A-Za-z0-9._ /(),:\u0027-]{1,120}$") then . else "unknown" end'
}

tier_b_show_resource() {
  local id="$1"
  [ -n "$id" ] || {
    printf '{}\n'
    return 0
  }
  az resource show --ids "$id" -o json --only-show-errors 2>/dev/null || printf '{}\n'
}

tier_b_log_progress() {
  local run="$1" response message rows categories
  local vm_name
  vm_name="$(tier_b_vm_name "$run")"
  local script
  script="$(cat <<'POWERSHELL'
$ErrorActionPreference = 'SilentlyContinue'
$steps = @{}
$categories = [ordered]@{
    'Write-Error' = $false
    'is corrupt' = $false
    'Validation failed' = $false
    'Deployment command failed' = $false
    'Aborting deployment' = $false
}
foreach ($file in Get-ChildItem -LiteralPath 'C:\LocalBox\Logs' -Filter '*.log' -File -ErrorAction SilentlyContinue | Sort-Object Name) {
    foreach ($line in Get-Content -LiteralPath $file.FullName -ErrorAction SilentlyContinue) {
        foreach ($match in [regex]::Matches($line, '\[Build cluster - Step ([0-9]+)/([0-9]+)\]')) {
            $steps[[int]$match.Groups[1].Value] = $match.Groups[2].Value
        }
        if ($line -match '^\s*Write-Error:') { $categories['Write-Error'] = $true }
        if ($line -match 'is corrupt') { $categories['is corrupt'] = $true }
        if ($line -match 'Validation failed') { $categories['Validation failed'] = $true }
        if ($line -match 'Deployment command failed') { $categories['Deployment command failed'] = $true }
        if ($line -match 'Aborting deployment') { $categories['Aborting deployment'] = $true }
    }
}
foreach ($number in ($steps.Keys | Sort-Object)) {
    Write-Output ("__TIERB_STEP:{0}/{1}" -f $number, $steps[$number])
}
foreach ($category in $categories.Keys) {
    if ($categories[$category]) { Write-Output ("__TIERB_ERROR:" + $category) }
}
POWERSHELL
)"
  response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS=300 cp_vm_run_command \
    "$RG_SITE" "$vm_name" tier-b-status "$script" --command-id RunPowerShellScript 2>/dev/null)" || {
    echo "Log progress: unavailable"
    echo "Errors in logs: no"
    return 0
  }
  message="$(jq -r '.value[]?.message // empty | strings' <<<"$response" 2>/dev/null || true)"
  rows="$(grep -oE '__TIERB_STEP:[0-9]+/[0-9]+' <<<"$message" |
    sort -t: -k2,2n | uniq | sed 's/^__TIERB_STEP:/[Build cluster - Step /; s/$/]/' || true)"
  if [ -n "$rows" ]; then
    printf '%s\n' "$rows"
  else
    echo "No LocalBox step headers found."
  fi
  categories="$(grep -oE '__TIERB_ERROR:(Write-Error|is corrupt|Validation failed|Deployment command failed|Aborting deployment)' \
    <<<"$message" | sed 's/^__TIERB_ERROR://' | awk '!seen[$0]++' |
    paste -sd ',' | sed 's/,/, /g' || true)"
  if [ -n "$categories" ]; then
    echo "Errors in logs: yes"
    printf 'Log error categories: %s\n' "$categories"
  else
    echo "Errors in logs: no"
  fi
}

tier_b_step_rows() {
  local settings="$1" label="$2" section
  if [ "$label" = Deployment ]; then
    section='$reported.deploymentStatus // $reported.DeploymentStatus // $reported.deployment_status // {}'
  else
    section='$reported.validationStatus // $reported.ValidationStatus // $reported.validation_status // {}'
  fi
  jq -r --arg label "$label" --argjson state "$settings" '
    ($state.properties.reportedProperties // $state.properties.ReportedProperties
      // $state.properties.reported_properties // $state.properties // {}) as $reported
    | ('"$section"') as $status
    | ($status.steps // $status.deploymentSteps // $status.deployment_steps // [])[]
    | [ $label,
        (.name // .stepName // .step_name // "unknown"
          | if type == "string" and test("^[A-Za-z0-9._ /(),:\u0027-]{1,120}$") then . else "unknown" end),
        (.status // .provisioningState // .provisioning_state // "unknown"
          | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end),
        (if ((.status // .provisioningState // .provisioning_state // "") | ascii_downcase)
              == "error" or
              ((.status // .provisioningState // .provisioning_state // "") | ascii_downcase)
              == "failed"
         then (.error.code // .errorCode // .error_code // "unknown"
           | if type == "string" and test("^[A-Za-z0-9._/-]{1,100}$") then . else "unknown" end)
         else "" end)]
    | @tsv
  ' <<<"$settings"
}

tier_b_group_deployment_row() {
  local name="$1" deployment
  deployment="$(az deployment group show --resource-group "$RG_SITE" --name "$name" \
    -o json --only-show-errors 2>/dev/null || printf '{}')"
  jq -r --arg name "$name" '
    (.properties.provisioningState // "unavailable") as $state
    | (.properties.error.code // .properties.error.details[0].code // "") as $error
    | [
        $name,
        (if ($state | type) == "string" and ($state | test("^[A-Za-z0-9._/-]{1,80}$"))
         then $state else "unknown" end),
        (if ($error | type) == "string" and ($error | test("^[A-Za-z0-9._/-]{1,100}$"))
         then $error else "" end)
      ] | @tsv
  ' <<<"$deployment"
}

# Prints the power operations of the host VM from the activity log of the last two days: time,
# operation, status and the kind of caller, never a caller's name or address.
tier_b_power_rows() {
  local vm_id="$1" events
  [ -n "$vm_id" ] || return 0
  events="$(az monitor activity-log list --resource-id "$vm_id" --offset 2d --max-events 1000 \
    -o json --only-show-errors 2>/dev/null || echo '[]')"
  jq -r '
    [ (if type == "array" then .[] else empty end)
      | select((.operationName.value // "") |
          test("/virtualMachines/(deallocate|powerOff|start|restart)/action$"; "i"))
      | select((.status.value // "") | test("^(Succeeded|Failed)$")) ]
    | sort_by(.eventTimestamp // "") | .[-10:][]
    | [ ((.eventTimestamp // "") | sub("\\.[0-9]+"; "") | sub("T"; " ") | sub("(Z|\\+00:00)$"; "")),
        ((.operationName.value // "") | split("/") | .[-2]),
        (.status.value // ""),
        ((.caller // "") |
          if test("@") then "user"
          elif test("^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$") then "application"
          elif test("^[A-Za-z][A-Za-z0-9.]{0,59}$") then .
          else "unknown" end) ]
    | @tsv
  ' <<<"$events" 2>/dev/null || true
}

# Prints the auto-shutdown schedules of virtual machines in the resource group: name, status,
# daily time, time zone and target machine.
tier_b_schedule_rows() {
  local resources="$1" id schedule
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    schedule="$(az resource show --ids "$id" -o json --only-show-errors 2>/dev/null)" || continue
    jq -r '
      [ (.name // "unknown"), (.properties.status // "unknown"),
        (.properties.dailyRecurrence.time // "unknown"), (.properties.timeZoneId // "unknown"),
        ((.properties.targetResourceId // "") | split("/") | .[-1]) ] | @tsv
    ' <<<"$schedule" 2>/dev/null || true
  done < <(jq -r '.[] | select((.type // "" | ascii_downcase) == "microsoft.devtestlab/schedules")
    | .id // empty' <<<"$resources" 2>/dev/null)
}

# Prints the policy assignments that apply to the resource group and whose names refer to
# shutting down, stopping or deallocating machines.
tier_b_shutdown_policy_rows() {
  local assignments
  assignments="$(az policy assignment list --resource-group "$RG_SITE" \
    --disable-scope-strict-match -o json --only-show-errors 2>/dev/null || echo '[]')"
  jq -r '
    (if type == "array" then .[] else empty end)
    | ((.displayName // .name // "") | tostring) as $name
    | select($name | test("shut ?down|dealloc|auto.?stop|power.?off|stop.*(vm|virtual|machine)"; "i"))
    | [ (if ($name | test("^[A-Za-z0-9 ._()/,:-]{1,120}$")) then $name else "(name withheld)" end),
        (.enforcementMode // "Default"),
        ((.scope // "") | if test("/managementGroups/"; "i") then "management group"
          elif test("/resourceGroups/"; "i") then "resource group" else "subscription" end) ]
    | @tsv
  ' <<<"$assignments" 2>/dev/null || true
}

# Classifies the detail of each failed validation or deployment step, nested steps included,
# into a fixed category. The detail text itself is never printed.
tier_b_failed_step_categories() {
  jq -r '
    def all_steps: (.steps // [])[] | (., all_steps);
    (.properties.reportedProperties // {}) as $reported
    | [($reported.validationStatus // {}), ($reported.deploymentStatus // {})][]
    | all_steps
    | select((.status // .provisioningState // "" | ascii_downcase) as $state
        | $state == "error" or $state == "failed")
    | ([(.exception // []), (.errorMessage // ""), (.message // "")] | flatten
        | map(tostring) | join(" ")) as $detail
    | [ (.name // "unknown"
          | if type == "string" and test("^[A-Za-z0-9._ /(),:\u0027-]{1,120}$") then . else "unknown" end),
        (if ($detail | test("SharedKey|shared key|KeyBasedAuthentication|key based authentication"; "i"))
           then "shared key access"
         elif ($detail | test("AuthorizationPermissionMismatch|AuthorizationFailure|Forbidden|\\b403\\b"; "i"))
           then "authorization"
         elif ($detail | test("PublicNetworkAccess|public network access"; "i")) then "public network access"
         elif ($detail | test("could not be resolved|name resolution|\\bDNS\\b"; "i")) then "name resolution"
         elif ($detail | test("timed out|timeout"; "i")) then "timeout"
         elif ($detail | test("certificate|\\bTLS\\b|\\bSSL\\b"; "i")) then "certificate or TLS"
         elif ($detail | test("^\\s*$")) then "no detail"
         else "other" end) ]
    | @tsv
  ' 2>/dev/null || true
}

# Prints the settings of the LocalBox staging storage account, which holds the cloud witness of
# the two-node instance; the witness validation connects with the account key.
tier_b_witness_storage_rows() {
  local resources="$1" id account
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    account="$(az storage account show --ids "$id" -o json --only-show-errors 2>/dev/null ||
      printf '{}')"
    jq -r '
      [ (.name // "unknown" | if test("^[a-z0-9]{3,24}$") then . else "unknown" end),
        (.allowSharedKeyAccess | if . == null then "not set (allowed)" else tostring end),
        (.publicNetworkAccess // "not set" | tostring),
        (.networkRuleSet.defaultAction // "not set" | tostring),
        (.minimumTlsVersion // "not set" | tostring) ]
      | map(if test("^[A-Za-z0-9 ._()-]{1,40}$") then . else "unknown" end)
      | @tsv
    ' <<<"$account" 2>/dev/null || true
  done < <(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.storage/storageaccounts")
    | select(.name | test("^localbox")) | .id // empty
  ' <<<"$resources" 2>/dev/null)
}

# Lists the writes to the LocalBox storage accounts in the last day, with the kind of caller,
# to show changes made after creation by automation outside the deployment.
tier_b_storage_write_rows() {
  local resources="$1" id events
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    events="$(az monitor activity-log list --resource-id "$id" --offset 1d -o json \
      --only-show-errors 2>/dev/null || echo '[]')"
    jq -r '
      (if type == "array" then .[] else empty end)
      | select((.operationName.value // "" | ascii_downcase)
          == "microsoft.storage/storageaccounts/write")
      | select((.status.value // "") as $status | $status == "Succeeded" or $status == "Failed")
      | [ ((.eventTimestamp // "unknown") | tostring | .[0:19]),
          (.status.value // "unknown"),
          (if ((.claims // {}).appid // "") != "" and ((.claims // {}).idtyp // "") == "app"
             then "application" elif ((.claims // {}).idtyp // "") == "user" then "user"
             elif ((.caller // "") | test("@")) then "user" else "application" end) ]
      | @tsv
    ' <<<"$events" 2>/dev/null || true
  done < <(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.storage/storageaccounts")
    | select(.name | test("^localbox")) | .id // empty
  ' <<<"$resources" 2>/dev/null)
}

# Lists policy assignments that refer to storage or key-based access, including inherited ones.
tier_b_storage_policy_rows() {
  local assignments
  assignments="$(az policy assignment list --resource-group "$RG_SITE" \
    --disable-scope-strict-match -o json --only-show-errors 2>/dev/null || echo '[]')"
  jq -r '
    (if type == "array" then .[] else empty end)
    | ((.displayName // .name // "") | tostring) as $name
    | select($name | test("storage|shared.?key|key.?(based|access)|local.?auth"; "i"))
    | [ (if ($name | test("^[A-Za-z0-9 ._()/,:\\[\\]-]{1,120}$")) then $name else "(name withheld)" end),
        (.enforcementMode // "Default"),
        ((.scope // "") | if test("/managementGroups/"; "i") then "management group"
          elif test("/resourceGroups/"; "i") then "resource group" else "subscription" end) ]
    | @tsv
  ' <<<"$assignments" 2>/dev/null || true
}

tier_b_status_snapshot() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-b-status <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init
  cp_deadline 15
  local run="$1" stack_state stack_json created_at age vm_name power progress group_progress resources
  TIER_B_STACK="$(tier_b_stack_name "$run")"
  stack_state="$(cp_stack_state "$TIER_B_STACK" "$RG_SITE")" || return 1
  [ "$stack_state" != not-found ] || {
    echo "The Tier B run does not exist."
    return 1
  }
  stack_json="$(az stack group show --name "$TIER_B_STACK" --resource-group "$RG_SITE" \
    -o json --only-show-errors)" || return 1
  created_at="$(jq -r '.tags.createdAt // empty' <<<"$stack_json")"
  if [[ "$created_at" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z?$ ]]; then
    age="$(( ($(date -u +%s) - $(date -u -d "$created_at" +%s)) / 3600 )) hours"
  else
    age=unknown
  fi
  vm_name="$(tier_b_vm_name "$run")"
  local power_code
  power_code="$(az vm get-instance-view --resource-group "$RG_SITE" --name "$vm_name" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    -o tsv --only-show-errors 2>/dev/null || true)"
  power="${power_code#PowerState/}"
  [[ "$power" =~ ^[a-zA-Z]+$ ]] || power=unknown
  group_progress="$(az group show --name "$RG_SITE" --query tags.DeploymentProgress -o tsv \
    --only-show-errors 2>/dev/null || true)"
  if ! grep -Eq "^[A-Za-z0-9 ._()/,:'-]{1,120}$" <<<"$group_progress" ||
    [ "$group_progress" = None ]; then
    group_progress=unknown
  fi
  progress="$(az vm show --resource-group "$RG_SITE" --name "$vm_name" \
    --query tags.DeploymentProgress -o tsv --only-show-errors 2>/dev/null || true)"
  if ! grep -Eq "^[A-Za-z0-9 ._()/,:'-]{1,120}$" <<<"$progress" || [ "$progress" = None ]; then
    progress=unknown
  fi
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1

  cp_section "Tier B run"
  printf '%s\t%s\t%s\t%s\n' "$TIER_B_STACK" "$age" "$vm_name" "$power" |
    cp_table "Stack" "Age" "Host VM" "Power state"
  local vm_id power_rows schedule_rows policy_rows
  vm_id="$(jq -r --arg name "$vm_name" '.[] | select((.type // "" | ascii_downcase) ==
    "microsoft.compute/virtualmachines" and .name == $name) | .id // empty' <<<"$resources" |
    head -n 1)"
  power_rows="$(tier_b_power_rows "$vm_id")"
  schedule_rows="$(tier_b_schedule_rows "$resources")"
  policy_rows="$(tier_b_shutdown_policy_rows)"
  cp_section "Host power events"
  printf '%s\n' "$power_rows" | cp_table "Time (UTC)" "Operation" "Status" "Caller"
  printf '%s\n' "$schedule_rows" |
    cp_table "Auto-shutdown schedule" "Status" "Daily time" "Time zone" "Machine"
  printf '%s\n' "$policy_rows" | cp_table "Shutdown policy assignment" "Enforcement" "Scope"
  local site_stack="cp-tierb-site-${run}" site_cluster="aks-tb${run#r}"
  local site_state site_connection site_releases_suspended site_flux
  site_state="$(cp_stack_state "$site_stack" "$RG_SITE" 2>/dev/null || echo unknown)"
  site_connection="$(az connectedk8s show --name "$site_cluster" --resource-group "$RG_SITE" \
    --query connectivityStatus -o tsv --only-show-errors 2>/dev/null || echo unavailable)"
  site_releases_suspended="$(az stack group show --name "$site_stack" --resource-group "$RG_SITE" \
    --query parameters.releasesSuspended.value -o tsv --only-show-errors 2>/dev/null || echo unavailable)"
  case "$site_releases_suspended" in
    true|True) site_releases_suspended=true ;;
    false|False) site_releases_suspended=false ;;
    *) site_releases_suspended=unknown ;;
  esac
  site_flux="$(az k8s-configuration flux list --cluster-name "$site_cluster" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null || echo '[]')"
  cp_section "Tier B site"
  printf '%s\t%s\t%s\t%s\n' "$site_stack" "$site_state" "$site_connection" \
    "$site_releases_suspended" |
    cp_table "Stack" "State" "Connected cluster" "Releases suspended"
  site_flux_summary="$(jq -r '.[] | [.name, (.complianceState // "unknown")] | @tsv' \
    <<<"$site_flux" 2>/dev/null || true)"
  printf '%s\n' "$site_flux_summary" | cp_table "Flux configuration" "Compliance"
  local site_flux_objects
  site_flux_objects="$(tier_b_flux_object_rows <<<"$site_flux" || true)"
  [ -z "$site_flux_objects" ] || printf '%s\n' "$site_flux_objects" |
    cp_table "Flux configuration" "Object not compliant" "Compliance" "Condition"
  printf '%s\t%s\n' "Resource group" "$group_progress" "Host VM" "$progress" |
    cp_table "DeploymentProgress location" "Value"

  cp_section "LocalBox resource group deployments"
  local group_deployment_rows
  group_deployment_rows="$(tier_b_group_deployment_row localcluster-validate)"
  group_deployment_rows+=$'\n'"$(tier_b_group_deployment_row localcluster-deploy)"
  printf '%s\n' "$group_deployment_rows" | cp_table "Deployment" "State" "Error code"

  cp_section "Azure Arc machines"
  local machine_rows="" machine_name machine_id machine_json machine_state
  while IFS=$'\t' read -r machine_name machine_id; do
    [ -n "$machine_id" ] || continue
    machine_json="$(tier_b_show_resource "$machine_id")"
    machine_state="$(jq -r '.properties.status // "unavailable"' <<<"$machine_json" |
      tier_b_safe_field)"
    machine_rows+="${machine_name}"$'\t'"${machine_state}"$'\n'
  done < <(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.hybridcompute/machines")
    | select((.name | ascii_downcase) == "azlhost1" or (.name | ascii_downcase) == "azlhost2")
    | [if (.name | ascii_downcase) == "azlhost1" then "AzLHOST1" else "AzLHOST2" end, (.id // "")] | @tsv
  ' <<<"$resources")
  printf '%s' "$machine_rows" | cp_table "Machine" "Status"

  cp_section "Azure Local instance"
  local instance_id instance_json instance_state deployment_settings settings_json
  instance_id="$(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.azurestackhci/clusters")
    | select((.name | ascii_downcase) == "localboxcluster") | .id
  ' <<<"$resources" | head -n 1)"
  instance_json="$(tier_b_show_resource "$instance_id")"
  instance_state="$(jq -r '.properties.provisioningState // "unavailable"' <<<"$instance_json" |
    tier_b_safe_field)"
  if [ -n "$instance_id" ]; then
    printf '%s\t%s\n' "localboxcluster" "$instance_state" |
      cp_table "Instance" "Provisioning state"
    deployment_settings="${instance_id%/}/deploymentSettings/default"
    settings_json="$(tier_b_show_resource "$deployment_settings")"
    local step_rows
    step_rows="$(tier_b_step_rows "$settings_json" Validation)"
    step_rows+="${step_rows:+$'\n'}$(tier_b_step_rows "$settings_json" Deployment)"
    if [ -n "$step_rows" ]; then
      printf '%s\n' "$step_rows" | cp_table "Stage" "Step" "Status" "Error code"
    else
      echo "Deployment steps: none"
    fi
  else
    instance_state=unavailable
    settings_json='{}'
    echo "Instance: unavailable"
    echo "Deployment steps: unavailable"
  fi
  local settings_states
  settings_states="$(jq -r '
    (.properties.reportedProperties // .properties.ReportedProperties
      // .properties.reported_properties // .properties // {}) as $reported |
    ["Operation", "Validation", "Deployment"][] as $name
    | (if $name == "Operation" then .properties // {}
      elif $name == "Validation" then
        ($reported.validationStatus // $reported.ValidationStatus // $reported.validation_status // {})
      else
        ($reported.deploymentStatus // $reported.DeploymentStatus // $reported.deployment_status // {})
      end) as $status
    | [$name, ($status.status // $status.provisioningState // "unavailable"
        | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end)]
    | @tsv
  ' <<<"$settings_json")"
  printf '%s\n' "$settings_states" | cp_table "Deployment settings" "Status"

  cp_section "Failed step details and witness storage"
  local detail_rows witness_rows write_rows storage_policy_rows
  detail_rows="$(tier_b_failed_step_categories <<<"$settings_json")"
  if [ -n "$detail_rows" ]; then
    printf '%s\n' "$detail_rows" | cp_table "Failed step" "Detail category"
  else
    echo "Failed step details: none"
  fi
  witness_rows="$(tier_b_witness_storage_rows "$resources")"
  if [ -n "$witness_rows" ]; then
    printf '%s\n' "$witness_rows" | cp_table "Storage account" "Shared key access" \
      "Public network access" "Default network rule" "Minimum TLS"
  else
    echo "Witness storage: none"
  fi
  write_rows="$(tier_b_storage_write_rows "$resources")"
  if [ -n "$write_rows" ]; then
    printf '%s\n' "$write_rows" | cp_table "Storage write (UTC)" "Status" "Caller"
  else
    echo "Storage writes: none"
  fi
  storage_policy_rows="$(tier_b_storage_policy_rows)"
  if [ -n "$storage_policy_rows" ]; then
    printf '%s\n' "$storage_policy_rows" | cp_table "Storage policy assignment" "Enforcement" "Scope"
  else
    echo "Storage policy assignments: none"
  fi

  cp_section "Arc resource bridge and custom location"
  local bridge_id custom_id bridge_json custom_json bridge_state custom_state
  bridge_id="$(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.resourceconnector/appliances")
    | select((.name | ascii_downcase | test("^(localbox|jumpstart)"))
      or ((.tags // {}).layer // "") == "tier-b") | .id
  ' <<<"$resources" | head -n 1)"
  custom_id="$(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.extendedlocation/customlocations")
    | select((.name | ascii_downcase) == "jumpstart") | .id
  ' <<<"$resources" | head -n 1)"
  bridge_json="$(tier_b_show_resource "$bridge_id")"
  custom_json="$(tier_b_show_resource "$custom_id")"
  bridge_state="$(jq -r '.properties.status // .properties.provisioningState // "unavailable"' \
    <<<"$bridge_json" | tier_b_safe_field)"
  custom_state="$(jq -r '.properties.provisioningState // "unavailable"' <<<"$custom_json" |
    tier_b_safe_field)"
  printf '%s\t%s\n' "Resource bridge" "$bridge_state" "Custom location" "$custom_state" |
    cp_table "Resource" "State"

  cp_section "LocalBox log progress"
  tier_b_log_progress "$run"

  local failed_step deployment_state validation_state failed_status
  failed_step="$(
    tier_b_step_rows "$settings_json" Validation |
      awk -F '\t' 'tolower($3) == "error" || tolower($3) == "failed" { print "failed"; exit }'
  )"
  [ -n "$failed_step" ] || failed_step="$(
    tier_b_step_rows "$settings_json" Deployment |
      awk -F '\t' 'tolower($3) == "error" || tolower($3) == "failed" { print "failed"; exit }'
  )"
  deployment_state="$(jq -r '
    .properties.reportedProperties.deploymentStatus.status
      // .properties.reportedProperties.deploymentStatus.provisioningState
      // .properties.reportedProperties.DeploymentStatus.status
      // .properties.deploymentStatus.status // ""
  ' <<<"$settings_json")"
  validation_state="$(jq -r '
    .properties.reportedProperties.validationStatus.status
      // .properties.reportedProperties.validationStatus.provisioningState
      // .properties.reportedProperties.ValidationStatus.status
      // .properties.validationStatus.status // ""
  ' <<<"$settings_json")"
  failed_status="$(jq -r '[
    .properties.reportedProperties.deploymentStatus.steps[]?,
    .properties.reportedProperties.validationStatus.steps[]?
  ] | any((.status // .provisioningState // "" | ascii_downcase) == "error"
      or (.status // .provisioningState // "" | ascii_downcase) == "failed")' \
    <<<"$settings_json")"
  local failed_group_deployment=false
  if awk -F '\t' 'tolower($2) == "failed" || tolower($2) == "error" { found = 1 }
    END { exit !found }' <<<"$group_deployment_rows"; then
    failed_group_deployment=true
  fi
  local power_lower="${power,,}"
  if [[ "$power_lower" =~ ^(deallocated|deallocating|stopped|stopping)$ ]] ||
    [ "$stack_state" = failed ] || [ -n "$failed_step" ] ||
    [ "$failed_status" = true ] || [[ "${deployment_state,,}" =~ ^(error|failed)$ ]] ||
    [[ "${validation_state,,}" =~ ^(error|failed)$ ]] ||
    [[ "${instance_state,,}" =~ ^(error|failed)$ ]] || [ "$failed_group_deployment" = true ]; then
    echo "failed"
  elif [ "$power_lower" = running ] && [[ "${deployment_state,,}" =~ ^(success|succeeded)$ ]] &&
    [ "${bridge_state,,}" = running ] && [ "${custom_state,,}" = succeeded ]; then
    echo "deployed"
  else
    echo "deploying"
  fi
  return 0
}

tier_b_status_probe() {
  local run="$1" summary fingerprint capture_status=0
  TIER_B_STATUS_LATEST=""
  if [ "${TIER_B_CAPTURE_PRINCIPALS:-false}" = true ]; then
    TIER_B_STACK="$(tier_b_stack_name "$run")"
    tier_b_save_localbox_principals || capture_status=$?
    if [ "$capture_status" -eq 3 ]; then
      printf '%s\n' "$TIER_B_STATUS_FINGERPRINT"
      return 1
    elif [ "$capture_status" -ne 0 ]; then
      TIER_B_STATUS_LATEST=""
      return 2
    fi
  fi
  if ! TIER_B_STATUS_LATEST="$(bash "${BASH_SOURCE[0]}" "$run")"; then
    TIER_B_STATUS_LATEST=""
    printf '%s\n' "$TIER_B_STATUS_FINGERPRINT"
    return 1
  fi
  summary="$(tail -n 1 <<<"$TIER_B_STATUS_LATEST")"
  case "$summary" in
    deployed) return 0 ;;
    failed) return 3 ;;
  esac
  fingerprint="$(awk '
    /^## / { section = $0 }
    /^\[Build cluster - Step [0-9]+\/[0-9]+\]$/ { print; next }
    /^\| (Resource group|Host VM|localcluster-validate|localcluster-deploy|AzLHOST1|AzLHOST2|Resource bridge|Custom location) \|/ { print; next }
    section == "## Azure Local instance" && /^\| (Operation|Validation|Deployment) \|/ { print }
  ' <<<"$TIER_B_STATUS_LATEST")"
  TIER_B_STATUS_FINGERPRINT="$fingerprint"
  if awk -F '|' '
    {
      name = $2; state = $3
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", name)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", state)
      name = tolower(name); state = tolower(state)
      if ((name == "localcluster-deploy" ||
          (NF == 4 && (name == "operation" || name == "validation" || name == "deployment"))) &&
          state !~ /^(|unknown|unavailable|not-found|none|succeeded|success|failed|error|canceled|cancelled)$/)
        active = 1
    }
    END { exit !active }
  ' <<<"$fingerprint"; then
    # shellcheck disable=SC2034
    CP_WAIT_ACTIVE=true
  fi
  printf '%s\n' "$fingerprint"
  return 1
}

tier_b_status_wait() {
  local run="$1" status=0 TIER_B_STATUS_LATEST="" TIER_B_STATUS_FINGERPRINT=""
  if [ "${TIER_B_CAPTURE_PRINCIPALS:-false}" = true ]; then
    cp_init
  fi
  CP_WAIT_PRESERVE_STATUS=3 cp_wait_progress "Tier B nested build" \
    "${CP_HOST_STALL_SECONDS:-3600}" tier_b_status_probe "$run" || status=$?
  [ -z "$TIER_B_STATUS_LATEST" ] || printf '%s\n' "$TIER_B_STATUS_LATEST"
  case "$status" in
    0|4|75) return "$status" ;;
    *) return 1 ;;
  esac
}

main() {
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  if [ "$#" -eq 2 ] && [ "$2" = "--wait" ]; then
    cp_run_id_ok "$1" || { echo "Invalid run ID."; return 1; }
    tier_b_status_wait "$1"
  else
    tier_b_status_snapshot "$@"
  fi
}

main "$@" 2>&1 | cp_sanitise
