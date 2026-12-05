#!/usr/bin/env bash
# Usage: /azure tier-b-status <run>
# Reports the LocalBox deployment progress and host state without exposing logs or credentials.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

tier_b_safe_field() {
  jq -r 'if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end'
}

tier_b_log_progress() {
  local run="$1" response message rows errors
  local vm_name
  vm_name="$(tier_b_vm_name "$run")"
  local script
  script="$(cat <<'POWERSHELL'
$ErrorActionPreference = 'SilentlyContinue'
$steps = @{}
$writeError = $false
foreach ($file in Get-ChildItem -LiteralPath 'C:\LocalBox\Logs' -Filter '*.log' -File -ErrorAction SilentlyContinue | Sort-Object Name) {
    foreach ($line in Get-Content -LiteralPath $file.FullName -ErrorAction SilentlyContinue) {
        foreach ($match in [regex]::Matches($line, '\[Build cluster - Step ([0-9]+)/([0-9]+)\]')) {
            $steps[[int]$match.Groups[1].Value] = $match.Groups[2].Value
        }
        if ($line -match 'Write-Error') {
            $writeError = $true
        }
    }
}
foreach ($number in ($steps.Keys | Sort-Object)) {
    Write-Output ("__TIERB_STEP:{0}/{1}" -f $number, $steps[$number])
}
Write-Output ("__TIERB_WRITE_ERROR:{0}" -f $writeError.ToString().ToLowerInvariant())
POWERSHELL
)"
  response="$(timeout 300 az vm run-command invoke --resource-group "$RG_SITE" --name "$vm_name" \
    --command-id RunPowerShellScript --scripts "$script" -o json --only-show-errors 2>/dev/null)" || {
    echo "Log progress: unavailable"
    echo "Write-Error lines: no"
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
  errors="$(grep -oE '__TIERB_WRITE_ERROR:(true|false)' <<<"$message" | tail -n 1 || true)"
  if [ "${errors##*:}" = true ]; then
    echo "Write-Error lines: yes"
  else
    echo "Write-Error lines: no"
  fi
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure tier-b-status <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init
  cp_deadline 15
  local run="$1" stack_state stack_json created_at age vm_name power progress resources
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
  progress="$(az group show --name "$RG_SITE" --query tags.DeploymentProgress -o tsv \
    --only-show-errors 2>/dev/null || true)"
  if ! grep -Eq '^[A-Za-z0-9 ._/-]{1,100}$' <<<"$progress"; then
    progress=unknown
  fi
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1

  cp_section "Tier B run"
  printf '%s\t%s\t%s\t%s\n' "$TIER_B_STACK" "$age" "$vm_name" "$power" |
    cp_table "Stack" "Age" "Host VM" "Power state"
  printf '%s\t%s\n' "DeploymentProgress" "$progress" | cp_table "Resource group tag" "Value"

  cp_section "Azure Arc machines"
  jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.hybridcompute/machines")
    | select((.name | ascii_downcase) == "azlhost1" or (.name | ascii_downcase) == "azlhost2")
    | [if (.name | ascii_downcase) == "azlhost1" then "AzLHOST1" else "AzLHOST2" end,
       (.properties.status // "unknown"
        | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end)]
    | @tsv
  ' <<<"$resources" | cp_table "Machine" "Status"

  cp_section "Azure Local instance"
  local instance_json instance_state deployment_settings steps settings_json
  instance_json="$(jq -c '
    .[] | select((.type | ascii_downcase) == "microsoft.azurestackhci/clusters")
    | select((.name | ascii_downcase) == "localboxcluster")
  ' <<<"$resources" | head -n 1 || true)"
  if [ -n "$instance_json" ]; then
    instance_state="$(jq -r '
      .properties.provisioningState // "unknown"
      | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end
    ' <<<"$instance_json")"
    printf '%s\t%s\n' "localboxcluster" "$instance_state" | cp_table "Instance" "Provisioning state"
    deployment_settings="$(jq -r '.id + "/deploymentSettings/default"' <<<"$instance_json")"
    settings_json="$(az resource show --ids "$deployment_settings" -o json --only-show-errors 2>/dev/null || echo '{}')"
    steps="$(jq -r '
      (.properties.deploymentStatus.steps // .properties.deploymentStatus.deploymentSteps
       // .properties.steps // [])[]
      | [(.name // .stepName // "unknown"
          | if type == "string" and test("^[A-Za-z0-9._ /-]{1,100}$") then . else "unknown" end),
         (.status // .provisioningState // "unknown"
          | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end),
         (if ((.status // .provisioningState // "") | ascii_downcase) == "failed"
             then (.error.code // .errorCode // "unknown"
               | if type == "string" and test("^[A-Za-z0-9._/-]{1,100}$") then . else "unknown" end)
             else "" end)]
      | @tsv
    ' <<<"$settings_json")"
    printf '%s\n' "$steps" | cp_table "Deployment step" "Status" "Error code"
  else
    instance_state=unknown
    settings_json='{}'
    echo "Instance: not found"
    echo "Deployment steps: none"
  fi

  cp_section "Arc resource bridge and custom location"
  jq -r '
    .[] | select(
      ((.type | ascii_downcase) == "microsoft.resourceconnector/appliances"
        and ((.name | ascii_downcase | test("^(localbox|jumpstart)"))
          or ((.tags // {}).layer // "") == "tier-b"))
      or ((.type | ascii_downcase) == "microsoft.extendedlocation/customlocations"
        and (.name | ascii_downcase) == "jumpstart")
    )
    | [(.name | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end),
       (.properties.provisioningState // .properties.status // "unknown"
        | if type == "string" and test("^[A-Za-z0-9._/-]{1,80}$") then . else "unknown" end),
       .type]
    | @tsv
  ' <<<"$resources" | cp_table "Resource" "State" "Type"

  cp_section "LocalBox log progress"
  tier_b_log_progress "$run"

  local failed_step bridge_state
  failed_step="$(jq -r '
    (.properties.deploymentStatus.steps // .properties.deploymentStatus.deploymentSteps
     // .properties.steps // [])[]
    | select(((.status // .provisioningState // "") | ascii_downcase) == "failed")
    | "failed"
  ' <<<"${settings_json:-{}}" 2>/dev/null | head -n 1 || true)"
  bridge_state="$(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.resourceconnector/appliances")
    | select(((.name | ascii_downcase | test("^(localbox|jumpstart)"))
      or ((.tags // {}).layer // "") == "tier-b"))
    | .properties.provisioningState // .properties.status // "unknown"
  ' <<<"$resources" | head -n 1)"
  if [ "$power" != running ] || [ "$stack_state" = failed ] || [ -n "$failed_step" ] ||
    [ "${instance_state,,}" = failed ]; then
    echo "failed"
  elif [ "${instance_state,,}" = succeeded ] && [[ "${bridge_state,,}" =~ ^(succeeded|running|connected)$ ]]; then
    echo "deployed"
  else
    echo "deploying"
  fi
  return 0
}

main "$@" 2>&1 | cp_sanitise
