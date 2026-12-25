#!/usr/bin/env bash
# Allowlisted Azure operations of the build, called by the "Azure operations" workflow.
# The only input is the first line of a comment of the repository owner; an operation is
# allowlisted only when a matching command file exists. Resource changes are documented per
# command, so the workflow itself stays unchanged.
set -euo pipefail

input="${1:-}"
line="${input%%$'\n'*}"
line="${line//$'\r'/}"
read -r -a words <<< "$line"
op="${words[1]:-help}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/azure-ops.d/lib.sh"
cp_command_start "$op" "${words[*]:1}"

echo "Command: \`$(printf '%s' "$line" | tr -cd 'a-zA-Z0-9 _./-')\`"
echo

case "$op" in
  help)
    cat <<'EOF'
Commands (read-only):

- `/azure whoami`: state of the subscription and the signed-in identity type
- `/azure quota <region> [<region> ...]`: vCPU quotas of the relevant VM families and the quotas of small Azure OpenAI models
- `/azure skus <region> <size> [<size> ...]`: availability, trusted launch support, generations and restrictions of VM sizes
- `/azure models <region>`: small Azure OpenAI models (mini, nano) and embedding models available in the region
- `/azure rg`: resources in the test resource group
- `/azure deployments`: deployments in the test resource group, with the errors of failed ones
EOF
    printf '\nDeployment, test and removal\n\n'
    for command_file in "$script_dir"/azure-ops.d/*.sh; do
      [ -f "$command_file" ] || continue
      [ "$(basename "$command_file")" = "lib.sh" ] && continue
      mapfile -t usage_details < <(cp_command_usage "$command_file")
      usage="${usage_details[0]:-}"
      purpose="${usage_details[1]:-}"
      [ -n "$usage" ] && printf -- '- `%s`: %s\n' "$usage" "$purpose"
    done
    ;;

  whoami|quota|skus|models|rg|deployments)
    source "$script_dir/azure-ops.d/_info.sh"
    cp_info "$op" "${words[@]:2}"
    ;;

  *)
    if [[ "$op" =~ ^[a-z][a-z0-9-]{1,30}$ ]] && [ -f "$script_dir/azure-ops.d/$op.sh" ]; then
      if [ "$op" = tier-a-run ]; then
        if [ "${CP_RUN_ID+x}" = x ]; then
          cp_run_id_ok "$CP_RUN_ID" || { echo "Invalid run ID."; exit 3; }
        else
          CP_RUN_ID="$(cp_new_run_id)"
        fi
        export CP_RUN_ID
        CP_COMMAND_RESULT_RESUME="CP_RUN_ID=$CP_RUN_ID ${words[*]:1}"
      fi
      if [ "$op" = build-release ] && [ "${#words[@]}" -eq 2 ]; then
        cp_release_source "$script_dir/.." || exit $?
        if CP_RELEASE_NUMBER="$(cp_release_default_version)"; then
          export CP_RELEASE_NUMBER
        # Exported for the result line resume command.
        # shellcheck disable=SC2034
          CP_COMMAND_RESULT_RESUME="CP_RELEASE_NUMBER=$CP_RELEASE_NUMBER CP_SOURCE_COMMIT=$CP_SOURCE_COMMIT CP_SOURCE_REPOSITORY=$CP_SOURCE_REPOSITORY build-release"
        else
          exit $?
        fi
      fi
      if command -v setsid >/dev/null 2>&1; then
        # Read by cp_command_interrupted after the child is started.
        # shellcheck disable=SC2034
        CP_COMMAND_CHILD_GROUP=true
        (trap - EXIT INT TERM; exec setsid bash "$script_dir/azure-ops.d/$op.sh" "${words[@]:2}") <&0 &
      else
        # Read by cp_command_interrupted after the child is started.
        # shellcheck disable=SC2034
        CP_COMMAND_CHILD_GROUP=false
        (trap - EXIT INT TERM; exec bash "$script_dir/azure-ops.d/$op.sh" "${words[@]:2}") <&0 &
      fi
      CP_COMMAND_CHILD_PID=$!
      if wait "$CP_COMMAND_CHILD_PID"; then
        unset CP_COMMAND_CHILD_PID
        unset CP_COMMAND_CHILD_GROUP
        exit 0
      else
        status=$?
        unset CP_COMMAND_CHILD_PID
        unset CP_COMMAND_CHILD_GROUP
        exit "$status"
      fi
    fi
    echo "Unknown command. Use \`/azure help\`."
    exit 1
    ;;
esac
