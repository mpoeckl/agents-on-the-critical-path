#!/usr/bin/env bash
# Usage: ./deploy.sh vault-remove [--preflight]
# Previews or removes Recovery Services vaults and backup data in the configured resource group.
set -euo pipefail
export CP_AZ_RETRY=true
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cp_enable_az_retries

vault_inventory() {
  local result status
  result="$(az resource list --resource-group "$AZURE_RESOURCE_GROUP" \
    --subscription "$AZURE_SUBSCRIPTION_ID" --resource-type Microsoft.RecoveryServices/vaults \
    -o json --only-show-errors 2>/dev/null)" || {
    status=$?; echo "Could not list Recovery Services vaults." >&2; return "$status";
  }
  jq -e 'type == "array" and all(.[];
    type == "object" and (.id | type == "string") and
    (.name | type == "string") and (.type | type == "string"))' <<<"$result" >/dev/null || {
    echo "Invalid Recovery Services vault inventory." >&2; return 1;
  }
  VAULTS="$result"
}

item_inventory() {
  local vault="$1" result status
  result="$(az backup item list --resource-group "$AZURE_RESOURCE_GROUP" \
    --subscription "$AZURE_SUBSCRIPTION_ID" --vault-name "$vault" \
    -o json --only-show-errors 2>/dev/null)" || {
    status=$?; echo "Could not list backup items." >&2; return "$status";
  }
  jq -e 'type == "array" and all(.[]; type == "object" and
    (.id | type == "string") and (.name | type == "string"))' <<<"$result" >/dev/null || {
    echo "Invalid backup item inventory." >&2; return 1;
  }
  ITEMS="$result"
}

container_inventory() {
  local vault="$1" type result status combined='[]'
  for type in AzureIaasVM MAB AzureStorage AzureWorkload; do
    result="$(az backup container list --resource-group "$AZURE_RESOURCE_GROUP" \
      --subscription "$AZURE_SUBSCRIPTION_ID" --vault-name "$vault" \
      --backup-management-type "$type" -o json --only-show-errors 2>/dev/null)" || {
      status=$?; echo "Could not list registered backup containers." >&2; return "$status";
    }
    jq -e 'type == "array" and all(.[]; type == "object" and
      (.name | type == "string"))' <<<"$result" >/dev/null || {
      echo "Invalid registered container inventory." >&2; return 1;
    }
    combined="$(jq -cn --argjson a "$combined" --argjson b "$result" '$a + $b')" || return 1
  done
  CONTAINERS="$combined"
}

check_item() {
  local id="$1" vault="$2" prefix
  prefix="/subscriptions/${AZURE_SUBSCRIPTION_ID,,}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.recoveryservices/vaults/${vault,,}/backupfabrics/"
  [[ "${id,,}" == "$prefix"* ]] &&
    [[ "${id,,}" =~ /backupfabrics/[^/]+/protectioncontainers/[^/]+/protecteditems/[^/]+$ ]]
}

check_container() {
  local id="$1" vault="$2" prefix
  prefix="/subscriptions/${AZURE_SUBSCRIPTION_ID,,}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.recoveryservices/vaults/${vault,,}/backupfabrics/"
  [[ "${id,,}" == "$prefix"* ]] &&
    [[ "${id,,}" =~ /backupfabrics/[^/]+/protectioncontainers/[^/]+$ ]]
}

soft_item() {
  jq -e '((.properties.resourceState // .resourceState // "") | ascii_downcase) == "softdeleted"
    or ((.properties.deleteState // .deleteState // "") | ascii_downcase) == "tobedeleted"
    or (.properties.isScheduledForDeferredDelete // .isScheduledForDeferredDelete // false)' \
    <<<"$1" >/dev/null
}

vault_sleep() {
  local delay="$1" remaining
  if [ -n "${CP_MAX_END_EPOCH:-}" ]; then
    [[ "$CP_MAX_END_EPOCH" =~ ^[0-9]+$ ]] || return 2
    remaining=$((10#$CP_MAX_END_EPOCH - $(date +%s)))
    (( remaining > 0 )) || return 75
    (( delay <= remaining )) || delay=$remaining
  fi
  cp_sleep "$delay" || return $?
  if [ -n "${CP_MAX_END_EPOCH:-}" ] && (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
    return 75
  fi
}

vault_mutate() {
  local output status attempt delay
  for attempt in 1 2 3 4; do
    if output="$(az "$@" 2>&1)"; then return 0; else status=$?; fi
    if (( attempt == 4 )) || ! cp_wait_transient_error "$output"; then
      echo "Recovery Services operation failed." >&2
      return "$status"
    fi
    case "$attempt" in 1) delay=30 ;; 2) delay=60 ;; *) delay=120 ;; esac
    vault_sleep "$delay" || return $?
  done
}

rehydrated() {
  local vault="$1" id="$2" item status
  item_inventory "$vault" || {
    status=$?; [ "$status" = 75 ] && return 75; return 2;
  }
  item="$(jq -c --arg id "$id" '[.[] | select(.id == $id)] | first // empty' <<<"$ITEMS")"
  [ -n "$item" ] || { echo "Backup item is missing after undelete." >&2; return 2; }
  if soft_item "$item"; then echo pending; return 1; fi
  echo restored
}

retention_message() {
  local item="$1" date
  date="$(jq -r '.properties.deferredDeleteTimeInUTC // .deferredDeleteTimeInUTC //
    .properties.scheduledPurgeDate // .scheduledPurgeDate // empty' <<<"$item")"
  if [[ "$date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}([Tt][0-9:.+Zz-]+)?$ ]]; then
    printf 'Backup retention blocks deletion until %s.\n' "$date" >&2
  else
    echo "Backup retention blocks deletion; the deletion date is not available from Azure." >&2
  fi
  printf 'Resume with %s\n' "${CP_VAULT_RESUME:-./deploy.sh --yes vault-remove}" >&2
}

wait_items() {
  local vault="$1" previous="" last=$SECONDS active item id interval="${CP_WAIT_INTERVAL:-15}"
  [[ "${CP_STALL_SECONDS:-300}" =~ ^[1-9][0-9]{0,5}$ && "$interval" =~ ^[0-9]{1,6}$ ]] || {
    echo "Invalid stall interval." >&2; return 1;
  }
  while :; do
    item_inventory "$vault" || return $?
    if [ "$ITEMS" = '[]' ]; then return 0; fi
    if [ "$ITEMS" != "$previous" ]; then
      previous="$ITEMS"; last=$SECONDS
      echo "Waiting for backup item removal."
    fi
    active=false
    while IFS= read -r item; do
      id="$(jq -r '.id' <<<"$item")"
      check_item "$id" "$vault" || { echo "Invalid backup item scope." >&2; return 1; }
      if soft_item "$item"; then
        retention_message "$item"
        return 75
      fi
      active=true
    done < <(jq -c '.[]' <<<"$ITEMS")
    [ "$active" = true ] || return 0
    if (( SECONDS - last >= ${CP_STALL_SECONDS:-300} )); then
      echo "Backup item removal stalled." >&2; return 4
    fi
    vault_sleep "$((10#$interval))" || return $?
  done
}

vault_permission_preflight() {
  local row vault id expected vault_count=0 account user_type account_name principal assignments
  local -a assignment_args=()
  while IFS= read -r row; do
    vault="$(jq -r '.name // ""' <<<"$row")"
    id="$(jq -r '.id // ""' <<<"$row")"
    expected="/subscriptions/${AZURE_SUBSCRIPTION_ID,,}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.recoveryservices/vaults/${vault,,}"
    [[ "${id,,}" = "$expected" && "$vault" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,49}$ ]] &&
      vault_count=$((vault_count + 1))
  done < <(jq -c '.[] | select((.type | ascii_downcase) ==
    "microsoft.recoveryservices/vaults")' <<<"$VAULTS")
  (( vault_count > 0 )) || return 0

  account="$(az account show -o json --only-show-errors 2>/dev/null)" || {
    echo "Could not identify the signed-in Azure principal; refusing vault removal." >&2
    return 3
  }
  user_type="$(jq -er '.user.type | select(. == "user" or . == "servicePrincipal")' \
    <<<"$account")" || {
    echo "Could not identify the signed-in Azure principal; refusing vault removal." >&2
    return 3
  }
  if [ -n "${CP_DEPLOYER_OBJECT_ID:-}" ]; then
    principal="$CP_DEPLOYER_OBJECT_ID"
  else
    case "$user_type" in
      user)
        principal="$(az ad signed-in-user show --query id -o tsv --only-show-errors 2>/dev/null)" || {
          echo "Could not read the signed-in user object ID; refusing vault removal." >&2
          return 3
        }
        ;;
      servicePrincipal)
        account_name="$(jq -er '.user.name | select(type == "string" and length > 0)' \
          <<<"$account")" || {
          echo "Could not read the signed-in service principal ID; refusing vault removal." >&2
          return 3
        }
        principal="$(az ad sp show --id "$account_name" --query id -o tsv \
          --only-show-errors 2>/dev/null)" || {
          echo "Could not read the signed-in service principal ID; refusing vault removal." >&2
          return 3
        }
        ;;
    esac
  fi
  [[ "$principal" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] || {
    echo "The signed-in Azure principal object ID is invalid; refusing vault removal." >&2
    return 3
  }

  while IFS= read -r row; do
    vault="$(jq -r '.name // ""' <<<"$row")"
    id="$(jq -r '.id // ""' <<<"$row")"
    expected="/subscriptions/${AZURE_SUBSCRIPTION_ID,,}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.recoveryservices/vaults/${vault,,}"
    [[ "${id,,}" = "$expected" && "$vault" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,49}$ ]] || continue
    assignment_args=(role assignment list --scope "$id" --assignee-object-id "$principal"
      --include-inherited --fill-principal-name false --output json --only-show-errors)
    if [ "$user_type" = user ]; then assignment_args+=(--include-groups); fi
    assignments="$(az "${assignment_args[@]}" 2>/dev/null)" || {
      echo "Could not verify Recovery Services vault permissions; refusing vault removal." >&2
      return 3
    }
    jq -e 'type == "array" and all(.[];
      type == "object" and (.roleDefinitionId | type == "string") and
      ((.condition // "") | type == "string"))' <<<"$assignments" >/dev/null || {
      echo "The Recovery Services vault role assignment inventory is malformed." >&2
      return 3
    }
    if ! jq -e --arg owner "8e3af657-a8ff-443c-a75c-2fe8c4bcb635" \
      --arg contributor "b24988ac-6180-42a0-ab88-20f7382dd24c" '
        any(.[];
          ((.condition // "") == "") and
          ((.roleDefinitionId | ascii_downcase | endswith("/" + $owner)) or
           (.roleDefinitionId | ascii_downcase | endswith("/" + $contributor)))
        )
      ' <<<"$assignments" >/dev/null; then
      printf 'Missing vault removal permission for %s. Assign Contributor or Owner at this vault or an inherited scope; Backup Contributor alone cannot delete the vault.\n' \
        "$vault" >&2
      return 3
    fi
  done < <(jq -c '.[] | select((.type | ascii_downcase) ==
    "microsoft.recoveryservices/vaults")' <<<"$VAULTS")
}

main() {
  local preflight=false
  if [ "$#" -eq 1 ] && [ "$1" = "--preflight" ]; then
    preflight=true
  else
    [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh vault-remove [--preflight]"
  fi
  cp_init
  cp_deadline 60
  local vault id item name state props row expected soft status management plans='[]' \
    plan manual_count=0 manual_detail=""
  vault_inventory || return $?
  if [ "$preflight" = true ]; then
    vault_permission_preflight
    return $?
  fi
  while IFS= read -r row; do
    vault="$(jq -r '.name // ""' <<<"$row")"
    id="$(jq -r '.id // ""' <<<"$row")"
    expected="/subscriptions/${AZURE_SUBSCRIPTION_ID,,}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.recoveryservices/vaults/${vault,,}"
    [[ "${id,,}" = "$expected" && "$vault" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,49}$ ]] || continue
    item_inventory "$vault" || return $?
    container_inventory "$vault" || return $?
    while IFS= read -r item; do
      id="$(jq -r '.id' <<<"$item")"
      check_item "$id" "$vault" || { echo "Invalid backup item scope." >&2; return 1; }
    done < <(jq -c '.[]' <<<"$ITEMS")
    while IFS= read -r item; do
      id="$(jq -r '.id // ""' <<<"$item")"
      [ -z "$id" ] || check_container "$id" "$vault" || {
        echo "Invalid registered container scope." >&2; return 1;
      }
    done < <(jq -c '.[]' <<<"$CONTAINERS")
    plan="$(jq -cn --argjson items "$ITEMS" --argjson containers "$CONTAINERS" '
      {
        items: [$items[] | . as $item |
          (.properties.backupManagementType // .backupManagementType // "") as $type |
          {id: $item.id, name: $item.name, type: $type, data: $item,
           soft: (((.properties.resourceState // .resourceState // "") | ascii_downcase) == "softdeleted"
             or ((.properties.deleteState // .deleteState // "") | ascii_downcase) == "tobedeleted"
             or (.properties.isScheduledForDeferredDelete // .isScheduledForDeferredDelete // false)),
           manual: (($type | ascii_downcase) != "azureiaasvm")}],
        containers: [$containers[] |
          (.properties.backupManagementType // .backupManagementType // "") as $type |
          {name: .name, type: $type,
           manual: (["azureiaasvm"] | index(($type | ascii_downcase)) == null)}]
      }')" || return 1
    plans="$(jq -cn --argjson old "$plans" --argjson plan "$plan" --arg name "$vault" \
      --arg id "$expected" '$old + [{name:$name,id:$id,items:$plan.items,containers:$plan.containers}]')" ||
      return 1
  done < <(jq -c '.[] | select((.type | ascii_downcase) ==
    "microsoft.recoveryservices/vaults")' <<<"$VAULTS")

  while IFS= read -r row; do
    vault="$(jq -r '.name' <<<"$row")"
    printf 'Recovery Services vault: %s\n' "$vault"
    while IFS= read -r item; do
      name="$(jq -r '.name | @json' <<<"$item")"
      management="$(jq -r '.type // "unknown"' <<<"$item")"
      if [ "$(jq -r '.manual' <<<"$item")" = true ]; then
        printf '  manual: %s %s\n' "$management" "$name"
        manual_count=$((manual_count + 1))
        [ -n "$manual_detail" ] || manual_detail="$vault: $management $name"
      else
        if [ "$(jq -r '.soft' <<<"$item")" = true ]; then soft="soft-deleted"
        else soft=protected; fi
        printf '  %s: %s (%s)\n' "$soft" "$name" "$management"
      fi
    done < <(jq -c '.items[]' <<<"$row")
    while IFS= read -r item; do
      name="$(jq -r '.name | @json' <<<"$item")"
      management="$(jq -r '.type // "unknown"' <<<"$item")"
      if [ "$(jq -r '.manual' <<<"$item")" = true ]; then
        printf '  manual: %s %s\n' "$management" "$name"
        manual_count=$((manual_count + 1))
        [ -n "$manual_detail" ] || manual_detail="$vault: $management $name"
      else
        printf '  registered: %s %s\n' "$management" "$name"
      fi
    done < <(jq -c '.containers[]' <<<"$row")
  done < <(jq -c '.[]' <<<"$plans")
  if (( manual_count > 0 )); then
    echo "Manual fallback: section 16.6 of docs/16-getting-started.md."
    if [ "${CP_ASSUME_YES:-false}" = true ]; then
      printf 'Manual cleanup required for %s. See the manual fallback in section 16.6.\n' \
        "$manual_detail" >&2
      return 1
    fi
    echo "Next: complete the manual fallback in section 16.6 before vault removal."
    return 0
  fi
  if [ "${CP_ASSUME_YES:-false}" != true ] && [ "$(jq 'length' <<<"$plans")" -gt 0 ]; then
    echo "Next: ./deploy.sh --yes vault-remove"
  fi
  [ "${CP_ASSUME_YES:-false}" = true ] || return 0
  vault_permission_preflight || return $?

  while IFS= read -r row; do
    vault="$(jq -r '.name' <<<"$row")"
    id="$(jq -r '.id' <<<"$row")"
    ITEMS="$(jq -c '[.items[] | .data + {properties:((.data.properties // {}) +
      {resourceState:(if .soft then "SoftDeleted" else "Registered" end),
       backupManagementType:.type})}]' <<<"$row")"
    printf 'Removing Recovery Services vault: %s\n' "$vault"
    props="$(az backup vault backup-properties show --resource-group "$AZURE_RESOURCE_GROUP" \
      --subscription "$AZURE_SUBSCRIPTION_ID" --name "$vault" -o json --only-show-errors \
      2>/dev/null)" || {
        status=$?; echo "Could not inspect vault protection settings." >&2; return "$status";
      }
    state="$(jq -r '[if type == "array" then .[] else . end |
      .properties.softDeleteFeatureState // .softDeleteFeatureState // empty] | first // ""' \
      <<<"$props")" || return 1
    case "${state,,}" in
      enabled|enable)
        vault_mutate backup vault backup-properties set --resource-group "$AZURE_RESOURCE_GROUP" \
          --subscription "$AZURE_SUBSCRIPTION_ID" --name "$vault" \
          --soft-delete-feature-state Disable -o none --only-show-errors || {
            status=$?; echo "Could not disable soft delete on the vault." >&2; return "$status";
          }
        props="$(az backup vault backup-properties show --resource-group "$AZURE_RESOURCE_GROUP" \
          --subscription "$AZURE_SUBSCRIPTION_ID" --name "$vault" -o json --only-show-errors \
          2>/dev/null)" || {
            status=$?; echo "Could not verify vault protection settings." >&2; return "$status";
          }
        state="$(jq -r '[if type == "array" then .[] else . end |
          .properties.softDeleteFeatureState // .softDeleteFeatureState // empty] | first // ""' \
          <<<"$props")" || return 1
        [[ "${state,,}" = disabled || "${state,,}" = disable ]] || {
          echo "Soft delete remains enabled." >&2; return 1;
        } ;;
      disabled|disable|alwayson) ;;
      *) echo "Unknown vault soft-delete state." >&2; return 1 ;;
    esac
    for soft in protected soft-deleted; do
      while IFS= read -r item; do
        id="$(jq -r '.id' <<<"$item")"
        if soft_item "$item"; then [ "$soft" = soft-deleted ] || continue
        else [ "$soft" = protected ] || continue; fi
        if [ "$soft" = soft-deleted ]; then
          if [ "${state,,}" = alwayson ]; then retention_message "$item"; return 75; fi
          vault_mutate backup protection undelete --ids "$id" --subscription "$AZURE_SUBSCRIPTION_ID" \
            -o none --only-show-errors || {
              status=$?; echo "Could not restore a soft-deleted backup item." >&2; return "$status";
            }
          cp_wait_progress "Backup item restoration" "${CP_STALL_SECONDS:-300}" \
            rehydrated "$vault" "$id" || return $?
        fi
        vault_mutate backup protection disable --ids "$id" --subscription "$AZURE_SUBSCRIPTION_ID" \
          --delete-backup-data true --yes -o none --only-show-errors || {
            status=$?; echo "Could not delete backup data." >&2; return "$status";
          }
      done < <(jq -c '.[]' <<<"$ITEMS")
    done
    wait_items "$vault" || return $?
    vault_mutate backup vault delete --resource-group "$AZURE_RESOURCE_GROUP" \
      --subscription "$AZURE_SUBSCRIPTION_ID" --name "$vault" --yes -o none \
      --only-show-errors || {
        status=$?; echo "Could not delete Recovery Services vault." >&2; return "$status";
      }
    status=0
    cp_wait_progress "Recovery Services vault removal" "${CP_STALL_SECONDS:-300}" \
      vault_absent "$vault" || status=$?
    (( status == 0 )) || return "$status"
  done < <(jq -c '.[]' <<<"$plans")
  if [ "${CP_ASSUME_YES:-false}" = true ] && [ "${CP_VAULT_SKIP_VERIFY:-false}" != true ]; then
    bash "$(dirname "${BASH_SOURCE[0]}")/verify-empty.sh"
  fi
}

vault_absent() {
  local vault="$1" status expected
  vault_inventory || {
    status=$?; [ "$status" = 75 ] && return 75; return 2;
  }
  expected="/subscriptions/${AZURE_SUBSCRIPTION_ID,,}/resourcegroups/${AZURE_RESOURCE_GROUP,,}/providers/microsoft.recoveryservices/vaults/${vault,,}"
  if jq -e --arg id "$expected" 'any(.[]; (.id | ascii_downcase) == $id)' \
    <<<"$VAULTS" >/dev/null; then
    echo present; return 1
  fi
  echo absent
}

main "$@" 2>&1 | cp_sanitise
