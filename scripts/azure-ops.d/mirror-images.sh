#!/usr/bin/env bash
# Usage: ./deploy.sh mirror-images
# Imports the pinned site images and charts into the private platform registry
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
started_machine=false
machine=""

cleanup() {
  local status="$?"
  trap - EXIT
  if [ "$started_machine" = true ]; then
    if ! timeout 180 az vm deallocate --resource-group "$RG_PLATFORM" --name "$machine" \
      --output none --only-show-errors >/dev/null 2>&1; then
      echo "Could not deallocate the build machine." >&2
      status=1
    fi
  fi
  exit "$status"
}

read_mirrors() {
  python3 - "$root/infra/bom.yaml" <<'PY'
import json
import re
import sys

try:
    lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
    start = lines.index("thirdParty:") + 1
    entries = []
    entry = None
    for line in lines[start:]:
        if line.lstrip().startswith("#"):
            continue
        if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]*:", line):
            break
        if line.startswith("  - name: "):
            entry = {"name": line[10:]}
            entries.append(entry)
        elif re.fullmatch(r"      - tier-[0abc]", line):
            continue
        else:
            match = re.fullmatch(r"    ([A-Za-z]+): ?(.*)", line)
            if not match or entry is None or match[1] in entry:
                raise ValueError()
            entry[match[1]] = match[2]
    else:
        raise ValueError()
    result = []
    seen = set()
    for entry in entries:
        if "mirror" not in entry:
            continue
        mirror, source, digest = entry["mirror"], entry["source"], entry["digest"]
        if not re.fullmatch(r"thirdparty/[a-z0-9][a-z0-9._/-]*", mirror):
            raise ValueError()
        if mirror in seen or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError()
        seen.add(mirror)
        source = source.removeprefix("oci://")
        match = re.fullmatch(
            r"([a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]+)?/"
            r"[a-z0-9]+(?:[._/-][a-z0-9]+)*)(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?",
            source,
        )
        if not match:
            raise ValueError()
        result.append({"mirror": mirror, "source": match[1], "digest": digest})
    if not result:
        raise ValueError()
    print(json.dumps(result, separators=(",", ":")))
except (OSError, ValueError, KeyError):
    print("Invalid third-party bill of materials.", file=sys.stderr)
    sys.exit(1)
PY
}

mirror_manifest_probe() {
  local resource_group="$1" machine="$2" registry="$3" client="$4" payload="$5"
  local require_all="${6:-false}" response result count present status index
  response="$(cp_capture_output cp_vm_run_command "$resource_group" "$machine" mirror-images '
set -- "$arg1" "$arg2" "$arg3"
python3 - "$1" "$2" "$3" <<'"'"'PY'"'"'
import base64
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    server, client, payload = sys.argv[1:]
    entries = json.loads(base64.b64decode(payload))
    no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    query = urllib.parse.urlencode({"api-version": "2018-02-01",
                                    "resource": "https://containerregistry.azure.net",
                                    "client_id": client})
    request = urllib.request.Request("http://169.254.169.254/metadata/identity/oauth2/token?" + query,
                                     headers={"Metadata": "true"})
    with no_proxy.open(request, timeout=15) as response:
        access = json.load(response)["access_token"]
    claims = access.split(".")[1]
    tenant = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["tid"]
    if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", tenant):
        raise ValueError()
    def post(path, values):
        data = urllib.parse.urlencode(values).encode()
        with no_proxy.open("https://" + server + path, data=data, timeout=30) as response:
            return json.load(response)
    refresh = post("/oauth2/exchange", {"grant_type": "access_token",
                   "service": server, "tenant": tenant, "access_token": access})["refresh_token"]
    statuses = []
    for entry in entries:
        try:
            token = post("/oauth2/token", {"grant_type": "refresh_token", "service": server,
                         "scope": "repository:" + entry["mirror"] + ":pull",
                         "refresh_token": refresh})["access_token"]
            request = urllib.request.Request(
                "https://" + server + "/v2/" + entry["mirror"] + "/manifests/" + entry["digest"],
                headers={"Authorization": "Bearer " + token,
                         "Accept": "application/vnd.oci.image.index.v1+json, "
                                   "application/vnd.oci.image.manifest.v1+json, "
                                   "application/vnd.docker.distribution.manifest.list.v2+json, "
                                   "application/vnd.docker.distribution.manifest.v2+json"},
                method="HEAD")
            try:
                with no_proxy.open(request, timeout=30) as response:
                    statuses.append("present" if response.status == 200 else "failed")
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    statuses.append("absent")
                elif error.code == 429:
                    statuses.append("throttled")
                elif error.code >= 500:
                    statuses.append("server-error")
                elif error.code == 401:
                    statuses.append("unauthorized")
                elif error.code == 403:
                    statuses.append("forbidden")
                else:
                    statuses.append("failed")
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                statuses.append("network-error")
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            statuses.append("network-error")
        except Exception:
            statuses.append("failed")
    print("MIRROR_RESULT=" + json.dumps(statuses, separators=(",", ":")))
except Exception:
    print("MIRROR_RESULT=" + json.dumps(["failed"]))
    sys.exit(1)
PY
' --parameters "arg1=$registry" "arg2=$client" "arg3=$payload" 2>&"$mirror_report_fd")" || {
    status=$?
    case "$status" in
      4|75) return "$status" ;;
    esac
    grep -Eq '^[[:space:]]*ERROR([[:space:]:]|$)' <<<"$response" ||
      response="ERROR: (RunCommandFailed) $response"
    printf '%s\n' "$response" | cp_mask_text >&2
    return "$status"
  }
  result="$(jq -r '.value[]?.message // empty' <<<"$response" |
    sed -n 's/^MIRROR_RESULT=//p')" || return 1
  count="$(printf '%s' "$payload" | base64 -d | jq 'length')"
  jq -e --argjson count "$count" 'type == "array" and length == $count and
    all(.[]; . == "present" or . == "absent" or . == "throttled" or
        . == "server-error" or . == "network-error" or
        . == "unauthorized" or . == "forbidden" or . == "failed")' \
    <<<"$result" >/dev/null 2>&1 || {
      echo "ERROR: (InvalidMirrorResult) Private registry check returned an invalid result." >&2
      return 2
    }
  mirror_result="$result"
  present=0
  for ((index = 0; index < count; index++)); do
    status="$(jq -r ".[$index]" <<<"$result")"
    case "$status" in
      present) present=$((present + 1)) ;;
      throttled)
        echo "ERROR: (TooManyRequests) Private registry manifest check should be retried." >&2
        return 1
        ;;
      server-error)
        echo "ERROR: (InternalServerError) Private registry manifest check should be retried." >&2
        return 1
        ;;
      network-error)
        echo "ERROR: (ConnectionReset) Private registry manifest check should be retried." >&2
        return 1
        ;;
      unauthorized)
        echo "ERROR: (Unauthorized) Private registry manifest request was refused." >&2
        return 2
        ;;
      forbidden)
        echo "ERROR: (Forbidden) Private registry manifest request was refused." >&2
        return 2
        ;;
      failed)
        echo "ERROR: (RegistryManifestFailed) Private registry manifest request failed." >&2
        return 2
        ;;
    esac
  done
  printf '%s/%s\n' "$present" "$count"
  [ "$require_all" != true ] || [ "$present" -eq "$count" ]
}

mirror_retryable_error() {
  [ "$mirror_retryable" = true ] || cp_wait_transient_error "$1"
}

mirror_start_import() {
  local registry_id="$1" source="$2" digest="$3" mirror="$4"
  local response status=0 remaining request
  mirror_retryable=false
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 75
  request="$(jq -cn --arg id "$registry_id" --arg source "$source" --arg digest "$digest" \
    --arg mirror "$mirror" '{action:"start",registry_id:$id,source:$source,digest:$digest,mirror:$mirror}')"
  response="$(cp_capture_output timeout "$remaining" python3 "$root/scripts/azure-ops.d/mirror-arm.py" \
    <<<"$request")" || status=$?
  if (( status == 0 )); then
    import_operation="$response"
    return 0
  fi
  case "$status" in
    4|75) return "$status" ;;
    10)
      mirror_retryable=true
      printf '%s Target: %s\n' "$response" "$mirror" >&"$mirror_report_fd"
      printf '%s Target: %s\n' "$response" "$mirror" >&2
      return 1
      ;;
    124)
      (( $(cp_remaining) > 0 )) || return 75
      echo "ERROR: (GatewayTimeout) Registry import request should be retried." >&2
      return 1
      ;;
  esac
  printf '%s\n' "${response:-ERROR: (ImportFailed) Image import request failed.}" >&2
  return "$status"
}

mirror_imports_probe() {
  local registry_id="$1" resource_group="$2" registry="$3" client="$4" payload="$5" entries="$6"
  local result index count mirror source digest operation state request response remaining code message now
  mirror_retryable=false
  mirror_manifest_probe "$resource_group" "$machine" "$registry" "$client" "$payload" || return $?
  result="$mirror_result"
  count="$(jq 'length' <<<"$entries")"
  for ((index = 0; index < count; index++)); do
    [ "$(jq -r ".[$index]" <<<"$result")" = present ] && continue
    mirror="$(jq -r ".[$index].mirror" <<<"$entries")"
    operation="${operations[$index]:-}"
    if [ "$operation" = retry ]; then
      now="$(date +%s)"
      if (( now < retry_at[index] )); then
        continue
      fi
      source="$(jq -r ".[$index].source" <<<"$entries")"
      digest="$(jq -r ".[$index].digest" <<<"$entries")"
      mirror_start_import "$registry_id" "$source" "$digest" "$mirror" || return $?
      operation="$import_operation"
      operations[index]="$operation"
    fi
    state="$(jq -r '.state // empty' <<<"$operation")"
    case "$state" in
      running)
        remaining="$(cp_remaining)"
        (( remaining > 0 )) || return 75
        request="$(jq -c --arg id "$registry_id" '. + {action:"poll",registry_id:$id}' <<<"$operation")"
        response="$(cp_capture_output timeout "$remaining" python3 "$root/scripts/azure-ops.d/mirror-arm.py" \
          <<<"$request")" || {
          code=$?
          if (( code == 10 )); then
            mirror_retryable=true
            printf '%s Target: %s\n' "$response" "$mirror" >&"$mirror_report_fd"
            printf '%s Target: %s\n' "$response" "$mirror" >&2
            return 1
          fi
          if (( code == 124 )); then
            (( $(cp_remaining) > 0 )) || return 75
            echo "ERROR: (GatewayTimeout) Registry import request should be retried." >&2
            return 1
          fi
          printf '%s Target: %s\n' "${response:-ERROR: (ImportOutcomeFailed) Import outcome could not be read.}" \
            "$mirror" >&2
          return "$code"
        }
        state="$(jq -r '.state // empty' <<<"$response")"
        case "$state" in
          running) ;;
          succeeded) operations[index]='{"state":"succeeded"}' ;;
          failed)
            code="$(jq -r '.code // "ImportFailed"' <<<"$response")"
            message="$(jq -r '.message // ""' <<<"$response")"
            case "$(jq -r '.retryable // false' <<<"$response"):$code" in
              true:*|*:TooManyRequests|*:InternalServerError|*:ServiceUnavailable|*:BadGateway|*:GatewayTimeout)
                retry_count[index]=$(( ${retry_count[index]:-0} + 1 ))
                remaining=$((1 << (retry_count[index] < 6 ? retry_count[index] : 6)))
                retry_at[index]=$(( $(date +%s) + remaining ))
                operations[index]=retry
                continue
                ;;
              *) echo "ERROR: ($code) Image import failed for $mirror. $message" >&2; return 2 ;;
            esac
            ;;
          *) echo "ERROR: (InvalidArmResponse) Invalid import outcome for $mirror." >&2; return 2 ;;
        esac
        ;;
      conflict)
        retry_count[index]=$(( ${retry_count[index]:-0} + 1 ))
        remaining=$((1 << (retry_count[index] < 6 ? retry_count[index] : 6)))
        retry_at[index]=$(( $(date +%s) + remaining ))
        operations[index]=retry
        ;;
      succeeded) ;;
      *) echo "ERROR: (InvalidArmResponse) Invalid import outcome for $mirror." >&2; return 2 ;;
    esac
  done
  [ "$(jq '[.[] | select(. == "present")] | length' <<<"$result")" -eq "$count" ]
}

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh mirror-images"
  cp_validate_mirror_credentials || return 1
  cp_init
  cp_deadline 90
  local entries outputs registry registry_id client state remaining payload result index count
  local mirror source digest status rows="" stall run_status=0
  local mirror_retryable=false mirror_report_fd
  # shellcheck disable=SC2034
  local CP_WAIT_TRANSIENT_PREDICATE=mirror_retryable_error
  exec {mirror_report_fd}>&2
  local import_operation
  local -a operations=() retry_count=() retry_at=()
  entries="$(read_mirrors)" || return 1
  remaining="$(cp_remaining)"
  outputs="$(timeout "$remaining" az stack group show --name cp-platform \
    --resource-group "$RG_PLATFORM" --query outputs -o json --only-show-errors 2>/dev/null)" ||
    cp_fail "Could not read platform outputs."
  registry="$(jq -er '.registryLoginServer.value | strings' <<<"$outputs")" ||
    cp_fail "The registry login server is missing."
  registry_id="$(jq -er '.registryId.value | strings' <<<"$outputs")" ||
    cp_fail "The registry resource ID is missing."
  client="$(jq -er '.buildIdentityClientId.value | strings' <<<"$outputs")" ||
    cp_fail "The build identity is missing."
  machine="$(jq -er '.buildMachineName.value | strings' <<<"$outputs")" ||
    cp_fail "The build machine is missing."
  if ! [[ "$registry" =~ ^[a-z0-9]+\.azurecr\.io$ ]] ||
    ! [[ "$client" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] ||
    ! [[ "$machine" =~ ^[a-zA-Z0-9][a-zA-Z0-9-]{0,63}$ ]]; then
    cp_fail "Invalid platform outputs."
  fi
  cp_build_machine_lease "$RG_PLATFORM" "$machine" || return $?
  if cp_build_machine_wait_for_run_commands "$RG_PLATFORM" "$machine" mirror-images; then
    :
  else
    run_status=$?
    case "$run_status" in 4|75) return "$run_status" ;; esac
    cp_fail "An existing build machine Run Command did not finish."
  fi
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || cp_fail "The mirror deadline expired."
  state="$(timeout "$remaining" az vm get-instance-view --resource-group "$RG_PLATFORM" \
    --name "$machine" --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    -o tsv --only-show-errors 2>/dev/null)" || cp_fail "Could not read build machine state."
  trap cleanup EXIT
  case "$state" in
    PowerState/deallocated)
      started_machine=true
      remaining="$(cp_remaining)"
      (( remaining > 0 )) || cp_fail "The mirror deadline expired."
      timeout "$remaining" az vm start --resource-group "$RG_PLATFORM" --name "$machine" \
        --output none --only-show-errors >/dev/null 2>&1 || cp_fail "Could not start build machine."
      ;;
    PowerState/running) ;;
    *) cp_fail "The build machine power state is unavailable." ;;
  esac
  payload="$(printf '%s' "$entries" | base64 -w 0)"
  stall="${CP_IMAGE_STALL_SECONDS:-1800}"
  cp_wait_progress "private registry manifest check" "$stall" \
    mirror_manifest_probe "$RG_PLATFORM" "$machine" "$registry" "$client" "$payload" ||
    run_status=$?
  if (( run_status != 0 )); then
    case "$run_status" in
      4|75) started_machine=false; return "$run_status" ;;
      *) cp_fail "Private registry check failed." ;;
    esac
  fi
  result="$mirror_result"
  count="$(jq 'length' <<<"$entries")"
  for ((index = 0; index < count; index++)); do
    mirror="$(jq -r ".[$index].mirror" <<<"$entries")"
    source="$(jq -r ".[$index].source" <<<"$entries")"
    digest="$(jq -r ".[$index].digest" <<<"$entries")"
    status="$(jq -r ".[$index]" <<<"$result")"
    if [ "$status" = absent ]; then
      if cp_wait_progress "starting image import $mirror" "$stall" \
        mirror_start_import "$registry_id" "$source" "$digest" "$mirror"; then
        operations[index]="$import_operation"
        status=imported
      else
        run_status=$?
        case "$run_status" in
          4|75) started_machine=false; return "$run_status" ;;
        esac
        return 1
      fi
    fi
    rows+="${mirror}"$'\t'"${status}"$'\n'
  done
  cp_wait_progress "third-party image imports" "$stall" \
    mirror_imports_probe "$registry_id" "$RG_PLATFORM" "$registry" "$client" "$payload" "$entries" ||
    run_status=$?
  if (( run_status != 0 )); then
    case "$run_status" in
      4|75) started_machine=false; return "$run_status" ;;
      *) cp_fail "Private registry image import did not complete." ;;
    esac
  fi
  printf '%s' "$rows" | cp_table "Repository" "Status"
}

main "$@"
