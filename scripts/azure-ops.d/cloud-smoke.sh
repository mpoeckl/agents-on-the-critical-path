#!/usr/bin/env bash
# Usage: ./deploy.sh cloud-smoke
# Runs the cloud-zone model endpoint smoke job and reports its content-free result.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

execution_status() {
  az containerapp job execution show --name "$1" --resource-group "$RG_CLOUD" \
    --job-execution-name "$2" --query properties.status -o tsv --only-show-errors
}

execution_finished() {
  local status
  status="$(execution_status "$1" "$2")" || return 1
  [[ "$status" == Succeeded || "$status" == Failed || "$status" == Stopped ]]
}

wait_for_execution() {
  cp_wait "cloud model smoke" "$3" execution_finished "$1" "$2"
}

main() {
  [ "$#" -eq 0 ] || { echo "Usage: ./deploy.sh cloud-smoke"; return 1; }
  cp_init || return 1
  cp_deadline 10 || return 1

  local execution status account deployment details row model_name model_version provisioning_state job
  local cloud_name_prefix
  cloud_name_prefix="$(cp_name_prefix cloud-zone)" || return 1
  job="${cloud_name_prefix}-model-smoke"
  execution="$(az containerapp job start --name "$job" --resource-group "$RG_CLOUD" \
    --query name -o tsv --only-show-errors)" || return 1
  [[ "$execution" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || {
    echo "The model smoke job did not return an execution."
    return 1
  }
  wait_for_execution "$job" "$execution" 600 || true
  status="$(execution_status "$job" "$execution" 2>/dev/null || echo unknown)"

  account="$(cp_stack_output cp-cloud "$RG_CLOUD" openAiAccountName)" || return 1
  account="$(jq -er 'select(type == "string" and length > 0 and . != "None")' <<<"$account")" || {
    echo "The cloud OpenAI account name is unavailable."
    return 1
  }
  deployment="$(cp_stack_output cp-cloud "$RG_CLOUD" openAiDeploymentName)" || return 1
  deployment="$(jq -er 'select(type == "string" and length > 0 and . != "None")' <<<"$deployment")" || {
    echo "The cloud OpenAI deployment name is unavailable."
    return 1
  }
  details="$(az cognitiveservices account deployment show --resource-group "$RG_CLOUD" \
    --name "$account" --deployment-name "$deployment" \
    --query '{modelName:properties.model.name,modelVersion:properties.model.version,provisioningState:properties.provisioningState}' \
    -o json --only-show-errors)" || return 1
  row="$(jq -er '[.modelName, .modelVersion, .provisioningState] | select(all(.[]; type == "string" and length > 0)) | @tsv' \
    <<<"$details")" || {
    echo "The cloud OpenAI deployment details are unavailable."
    return 1
  }
  IFS=$'\t' read -r model_name model_version provisioning_state <<<"$row"
  printf 'Model smoke job\t%s\t\nModel deployment\t%s %s\t%s\n' \
    "$status" "$model_name" "$model_version" "$provisioning_state" |
    cp_table "Check" "Details" "State"
  [ "$status" = Succeeded ]
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
