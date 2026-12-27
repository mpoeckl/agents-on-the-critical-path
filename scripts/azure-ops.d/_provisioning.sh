#!/usr/bin/env bash
# shellcheck shell=bash
# Content-free diagnostics of the cloud provisioning job, used by cloud-zone-up and
# cloud-provision-logs. Only allowlisted provisioning lines and platform events are printed.

CP_PROVISIONING_JOB=""
# Result and failure lines of python -m critical_path.core.provisioning.
CP_PROVISIONING_LINE='^(database: (created|present)|migrations: [0-9]+ applied|unit (workflow-host|exchange-relay|partner-exchange|notification-service): identity (present|created), user (present|created), role (present|created), mapping (present|created|not required)|(failed|refused):[a-z-]+ step=[a-z:-]+ error=[A-Za-z0-9]+( sql=[0-9]+)?)$'
CP_EXECUTION_PATTERN='^[a-z0-9][a-z0-9-]{0,62}$'

cp_provisioning_require_job() {
  local job="${1:-}"
  [ -n "$job" ] || {
    echo "The cloud provisioning job name is unavailable; run ./deploy.sh cloud-zone-up or ./deploy.sh cloud-provision-logs." >&2
    return 1
  }
}

cp_provisioning_start_or_reuse() {
  local job="$1" executions execution image entry execution_image matching="" wait_status=0
  cp_provisioning_require_job "$job" || return 1
  image="$(az containerapp job show --name "$job" --resource-group "$RG_CLOUD" \
    --query 'properties.template.containers[0].image' -o tsv --only-show-errors)" || return 1
  [ -n "$image" ] && [ "$image" != None ] || {
    echo "The provisioning job image is unavailable." >&2
    return 1
  }
  executions="$(az containerapp job execution list --name "$job" --resource-group "$RG_CLOUD" \
    -o json --only-show-errors)" || return 1
  executions="$(jq -c '(if type == "array" then . else (.value // []) end)
    | [.[] | select((.properties.status // "" | ascii_downcase) == "running"
        or (.properties.status // "" | ascii_downcase) == "processing")]
    | sort_by(.properties.startTime // "") | .[]' <<<"$executions")" ||
    return 1
  while IFS= read -r entry; do
    [ -n "$entry" ] || continue
    execution="$(jq -r '.name // empty' <<<"$entry")" || return 1
    [[ "$execution" =~ $CP_EXECUTION_PATTERN ]] || {
      echo "The provisioning job did not return an execution." >&2
      return 1
    }
    execution_image="$(jq -r '.properties.template.containers[0].image // empty' <<<"$entry")" ||
      return 1
    if [ "$execution_image" = "$image" ]; then
      matching="$execution"
    else
      wait_status=0
      cp_provisioning_wait_execution "$job" "$execution" >&2 || wait_status=$?
      [ "$wait_status" -eq 0 ] || return "$wait_status"
    fi
  done <<<"$executions"
  execution="$matching"
  if [ -z "$execution" ]; then
    execution="$(az containerapp job start --name "$job" --resource-group "$RG_CLOUD" \
      --query name -o tsv --only-show-errors)" || return 1
  fi
  [[ "$execution" =~ $CP_EXECUTION_PATTERN ]] || {
    echo "The provisioning job did not return an execution."
    return 1
  }
  printf '%s\n' "$execution"
}

cp_provisioning_execution_progress() {
  local job="$1" execution="$2" response status
  response="$(az containerapp job execution show --name "$job" --resource-group "$RG_CLOUD" \
    --job-execution-name "$execution" -o json --only-show-errors)" || return 1
  status="$(jq -er '.properties.status | strings' <<<"$response")" || return 1
  printf '%s\n' "$(jq -r '[.properties.status // "unknown",
    .properties.startTime // "", .properties.endTime // ""] | @tsv' <<<"$response")"
  # CP_WAIT_ACTIVE is consumed by cp_wait_progress.
  # shellcheck disable=SC2034
  case "${status,,}" in
    succeeded|failed|stopped|canceled|cancelled) return 0 ;;
    running|processing) CP_WAIT_ACTIVE=true ;;
  esac
  return 1
}

cp_provisioning_wait_execution() {
  local job="$1" execution="$2"
  cp_wait_progress "cloud provisioning execution $execution" \
    "${CP_PROVISIONING_STALL_SECONDS:-900}" cp_provisioning_execution_progress "$job" "$execution"
}

# The job log stream is a command of the Container Apps CLI extension. The pinned extension is
# installed into a directory of its own, so that the other Container Apps commands of the run
# keep using the core CLI.
cp_provisioning_extension() {
  [ -n "${CP_PROVISIONING_EXTENSION_DIR:-}" ] && return 0
  CP_PROVISIONING_EXTENSION_DIR="$(mktemp -d)" || return 1
  if ! AZURE_EXTENSION_DIR="$CP_PROVISIONING_EXTENSION_DIR" az extension add --name containerapp \
    --version "${CP_CONTAINERAPP_EXTENSION_VERSION:-1.3.0b5}" --allow-preview true --yes \
    --only-show-errors >/dev/null 2>&1; then
    rm -rf "$CP_PROVISIONING_EXTENSION_DIR"
    CP_PROVISIONING_EXTENSION_DIR=""
    return 1
  fi
}

# Writes the provision container's log of one execution to a file in text format: up to 300
# past lines and, with follow, new lines until the container ends or the time limit is reached.
# A time limit of zero leaves the stream running until it is stopped.
# An interrupt ends the stream so that the CLI writes what it has read; the process ID of the
# stream is kept in <file>.pid while it runs.
cp_provisioning_stream() {
  local execution="$1" file="$2" seconds="$3" follow="${4:-false}" pid executable
  local job="${CP_PROVISIONING_JOB:-}"
  local -a arguments
  cp_provisioning_require_job "$job" || return 1
  [[ "$execution" =~ $CP_EXECUTION_PATTERN ]] && [ -n "${CP_PROVISIONING_EXTENSION_DIR:-}" ] ||
    return 1
  executable="$(type -P az)" || return 1
  arguments=(containerapp job logs show
    --name "$job" --resource-group "$RG_CLOUD" --execution "$execution"
    --container provision --format text --tail 300 --follow "$follow" --only-show-errors)
  # Unbuffered output keeps the lines that were read when the stream is interrupted.
  if command -v timeout >/dev/null 2>&1; then
    AZURE_EXTENSION_DIR="$CP_PROVISIONING_EXTENSION_DIR" PYTHONUNBUFFERED=1 \
      timeout --signal=INT --kill-after=10 "$seconds" "$executable" "${arguments[@]}" \
      >"$file" 2>/dev/null &
  else
    AZURE_EXTENSION_DIR="$CP_PROVISIONING_EXTENSION_DIR" PYTHONUNBUFFERED=1 \
      "$executable" "${arguments[@]}" >"$file" 2>/dev/null &
  fi
  pid=$!
  printf '%s\n' "$pid" >"$file.pid"
  wait "$pid" || true
  rm -f "$file.pid"
  [ -s "$file" ]
}

# Follows the log while the execution runs, until the stream returns lines or a stop file
# exists; a replica's log is only readable while the replica exists.
cp_provisioning_follow() {
  local execution="$1" file="$2"
  cp_provisioning_require_job "${CP_PROVISIONING_JOB:-}" || return 1
  while [ ! -e "$file.stop" ]; do
    cp_provisioning_stream "$execution" "$file" 0 true && return 0
    sleep 5
  done
  return 1
}

# Lets a follower finish its stream for up to 30 seconds, then interrupts it.
cp_provisioning_stop() {
  local pid="$1" file="$2" waited=0
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 30 ]; do
    sleep 2
    waited=$((waited + 2))
  done
  touch "$file.stop"
  if [ -s "$file.pid" ]; then
    kill -INT "$(cat "$file.pid")" 2>/dev/null || true
  fi
  wait "$pid" 2>/dev/null || true
  rm -f "$file.stop" "$file.pid"
}

# Prints the allowlisted provisioning lines of a text log. The stream prefixes each line with a
# time stamp and may add the stream name and a log tag; everything else is dropped.
cp_provisioning_lines() {
  stdbuf -oL tr -d '\r' | sed -u -E \
    -e 's/^[[(]?[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9:.,]+(Z|[+-][0-9]{2}:?[0-9]{2})?[])]?[[:space:]]+//' \
    -e 's/^(stdout|stderr)[[:space:]]+//' -e 's/^[FP][[:space:]]+//' -e 's/[[:space:]]+$//' |
    grep --line-buffered -E "$CP_PROVISIONING_LINE" || true
}

# Prints the platform events of one execution from the platform workspace, one tab-separated
# row per event (time, reason, message): image pulls, container starts and exits. Returns 2
# when the workspace cannot be queried.
cp_provisioning_events() {
  local execution="$1" customer_id query body response status=0
  local job="${CP_PROVISIONING_JOB:-}"
  cp_provisioning_require_job "$job" || return 1
  [[ "$execution" =~ $CP_EXECUTION_PATTERN ]] || return 2
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId 2>/dev/null)" ||
    return 2
  customer_id="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer_id")" || return 2
  query="union isfuzzy=true
  (ContainerAppSystemLogs
    | where JobName == '${job}' and ReplicaName startswith '${execution}'
    | project TimeGenerated, Reason, Log),
  (AzureDiagnostics
    | where Category == 'ContainerAppSystemLogs'
    | extend JobName = tostring(column_ifexists('JobName_s', '')),
        ReplicaName = tostring(column_ifexists('ReplicaName_s', '')),
        Reason = tostring(column_ifexists('Reason_s', '')),
        Log = tostring(column_ifexists('Log_s', ''))
    | where JobName == '${job}' and ReplicaName startswith '${execution}'
    | project TimeGenerated, Reason, Log)
| order by TimeGenerated asc
| take 40"
  body="$(mktemp)" || return 2
  chmod 600 "$body"
  jq -cn --arg query "$query" '{query:$query,timespan:"P1D"}' >"$body" || {
    rm -f "$body"
    return 2
  }
  response="$(az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${customer_id}/query" \
    --resource https://api.loganalytics.io --body "@$body" -o json --only-show-errors \
    2>/dev/null)" || status=$?
  rm -f "$body"
  [ "$status" -eq 0 ] || return 2
  jq -r '.tables[0].rows[]?
    | [(.[0] | tostring | .[11:19]), (.[1] | tostring), (.[2] | tostring)]
    | map(gsub("[\t\r\n|`]"; " ") | .[0:240]) | @tsv' <<<"$response"
}

# Reports the provisioning lines and the platform events of a failed or finished execution.
# Platform events reach the workspace some minutes after they occur; a wait of up to
# CP_PROVISIONING_EVENTS_WAIT seconds applies only while the workspace answers without events.
cp_provisioning_report() {
  local execution="$1" file="$2" events status deadline lines=0
  cp_provisioning_require_job "${CP_PROVISIONING_JOB:-}" || return 1
  # Without a result or failure line from the follower, the past lines are read once more.
  if [ ! -s "$file" ] || [ -z "$(cp_provisioning_lines <"$file")" ]; then
    if cp_provisioning_extension && cp_provisioning_stream "$execution" "$file.read" 120 false; then
      mv "$file.read" "$file"
    fi
    rm -f "$file.read"
  fi
  if [ -s "$file" ]; then
    lines="$(wc -l <"$file" | tr -d ' ')"
  fi
  printf 'Provisioning log lines read: %s\n' "$lines"
  if [ -s "$file" ]; then
    cp_provisioning_lines <"$file"
  fi
  deadline=$((SECONDS + ${CP_PROVISIONING_EVENTS_WAIT:-240}))
  while true; do
    status=0
    events="$(cp_provisioning_events "$execution")" || status=$?
    if [ "$status" -ne 0 ] || [ -n "$events" ] || [ "$SECONDS" -ge "$deadline" ]; then
      break
    fi
    sleep 30
  done
  cp_section "Provisioning platform events"
  if [ "$status" -ne 0 ]; then
    echo "Platform events are unavailable."
  else
    printf '%s' "$events" | cp_table "Time" "Reason" "Event"
  fi
}
