#!/usr/bin/env bash
# Usage: ./deploy.sh platform-down
# Removes the platform layer after dependent stacks have been removed
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh platform-down"
  cp_init
  local group stacks dependent resources state cleanup_ids managed_ids machine_name status
  local application_id="" rules='{"value":[]}' own_rule=""
  declare -A seen=()
  for group in "$RG_CLOUD" "$RG_SITE"; do
    [ -n "${seen[$group]:-}" ] && continue
    seen["$group"]=1
    stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)"
    dependent="$(jq -r '
      .[] | select(.name == "cp-cloud" or
        (.name | startswith("cp-site-") or startswith("cp-tierb-"))) | .name
    ' <<<"$stacks")"
    if [ -n "$dependent" ]; then
      printf 'Cannot remove the platform while dependent stacks remain:\n%s\n' "$dependent"
      echo "Run ./deploy.sh sweep --all and ./deploy.sh cloud-zone-down first."
      echo "For Tier B stacks, run ./deploy.sh tier-b-down <run> first."
      return 1
    fi
  done

  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return $?
  if [ "$state" != not-found ]; then
    application_id="$(cp_stack_output cp-platform "$RG_PLATFORM" applicationInsightsId | jq -r '. // empty')"
    machine_name="$(cp_stack_output cp-platform "$RG_PLATFORM" buildMachineName |
      jq -er 'strings | select(length > 0)')" ||
      cp_fail "The platform build machine name is unavailable; cannot safely remove the platform."
    cp_build_machine_lease "$RG_PLATFORM" "$machine_name" || return $?
    if cp_build_machine_wait_for_run_commands "$RG_PLATFORM" "$machine_name" platform-down; then
      :
    else
      status=$?
      return "$status"
    fi
  fi
  if [ -n "$application_id" ]; then
    if rules="$(az rest --method get \
      --url "${application_id%/providers/*}/providers/Microsoft.AlertsManagement/smartDetectorAlertRules?api-version=2021-04-01" \
      --output json --only-show-errors 2>/dev/null)" &&
      jq -e '(.value | type) == "array" and (.nextLink // "") == ""' <<<"$rules" >/dev/null 2>&1; then
      own_rule="$(jq -r --arg app "$application_id" '
        .value[] | select(
          (.type | ascii_downcase) == "microsoft.alertsmanagement/smartdetectoralertrules" and
          (.name | ascii_downcase) == ("Failure Anomalies - " + ($app | split("/") | last) | ascii_downcase) and
          .properties.detector.id == "FailureAnomaliesDetector" and
          (.properties.scope | map(ascii_downcase)) == [($app | ascii_downcase)])
        | .id
      ' <<<"$rules")"
    else
      echo "Smart detection resources kept because the rules could not be listed."
    fi
  fi

  resources="$(az resource list --resource-group "$RG_PLATFORM" -o json --only-show-errors)"
  if [ -n "$own_rule" ]; then
    local resource_id resource_type resource_name action_group_id alert_api references shared=false
    action_group_id="$(jq -r '
      .[] | select((.type | ascii_downcase) == "microsoft.insights/actiongroups" and
        (.name | ascii_downcase) == "application insights smart detection") | .id
    ' <<<"$resources")"
    if [ -n "$action_group_id" ]; then
      for alert_api in \
        "Microsoft.AlertsManagement/smartDetectorAlertRules?api-version=2021-04-01" \
        "Microsoft.AlertsManagement/actionRules?api-version=2021-08-08" \
        "Microsoft.AlertsManagement/prometheusRuleGroups?api-version=2023-03-01" \
        "Microsoft.Insights/metricAlerts?api-version=2018-03-01" \
        "Microsoft.Insights/scheduledQueryRules?api-version=2023-12-01" \
        "Microsoft.Insights/activityLogAlerts?api-version=2020-10-01"; do
        if ! references="$(az rest --method get \
          --url "${application_id%%/resourceGroups/*}/providers/$alert_api" \
          --output json --only-show-errors 2>/dev/null)" ||
          ! jq -e '(.value | type) == "array" and
          all(.value[]; (.id | type) == "string") and
          (.nextLink // "") == ""' <<<"$references" >/dev/null 2>&1; then
          echo "Microsoft.Insights/actionGroups Application Insights Smart Detection kept because its references could not be verified."
          shared=true
          break
        fi
        if jq -e --arg rule "$own_rule" --arg group "$action_group_id" '
          any(.value[] | select((.id | ascii_downcase) != ($rule | ascii_downcase));
            any(.. | strings; ascii_downcase == ($group | ascii_downcase)))
        ' <<<"$references" >/dev/null; then
          shared=true
          break
        fi
      done
    fi
    managed_ids="$(az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
      --query 'resources[].id' --output json --only-show-errors)"
    cleanup_ids="$(jq -r --arg rule "$own_rule" --arg group "$action_group_id" \
      --argjson managed "$managed_ids" --argjson shared "$shared" '
      sort_by(if (.type | ascii_downcase) == "microsoft.insights/actiongroups" then 0 else 1 end)
      | .[] | . as $resource | select(
        ((.type | ascii_downcase) == "microsoft.alertsmanagement/smartdetectoralertrules" and
         (.id | ascii_downcase) == ($rule | ascii_downcase) and
         all($managed[]; ascii_downcase != ($resource.id | ascii_downcase))) or
        ((.type | ascii_downcase) == "microsoft.insights/actiongroups" and
         .id == $group and ($shared | not)))
      | [.id, .type, .name] | @tsv
    ' <<<"$resources")"
    while IFS=$'\t' read -r resource_id resource_type resource_name; do
      [ -n "$resource_id" ] || continue
      az resource delete --ids "$resource_id" --only-show-errors --output none
      printf 'Deleted %s %s\n' "$resource_type" "$resource_name"
    done <<<"$cleanup_ids"
  fi
  cp_stack_down cp-platform "$RG_PLATFORM"
  bash "$(dirname "${BASH_SOURCE[0]}")/verify-empty.sh"
}

main "$@" 2>&1 | cp_sanitise
