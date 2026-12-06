#!/usr/bin/env bash
set -euo pipefail
umask 077

action="${1:-invalid}"
run="${2:-}"
decision_id="${3:-}"
handoff_id="${4:-}"

usage_error=0
case "$action" in
  login|prepare|remove)
    [ "$#" -eq 2 ] || usage_error=1
    ;;
  commit)
    [ "$#" -eq 4 ] || usage_error=1
    ;;
  *)
    usage_error=1
    ;;
esac
[[ "$run" =~ ^t[0-9a-f]{6}$ ]] || usage_error=1
if [ "$action" = commit ]; then
  [[ "$decision_id" =~ ^dec-[0-9A-HJKMNP-TV-Z]{26}$ ]] || usage_error=1
  [[ "$handoff_id" =~ ^ho-[0-9A-HJKMNP-TV-Z]{26}$ ]] || usage_error=1
fi

emit_result() {
  python3 - "$action" "$job_state" "$runner_line" "${pod_state:-}" <<'PY'
import json
import sys

try:
    result = json.loads(sys.argv[3]) if sys.argv[3] else None
except ValueError:
    result = None
output = {"action": sys.argv[1], "job": sys.argv[2], "result": result}
if sys.argv[4]:
    output["pod"] = sys.argv[4]
print(json.dumps(output, separators=(",", ":")))
PY
}

if [ "$usage_error" -ne 0 ]; then
  job_state=failed
  runner_line=""
  emit_result
  exit 2
fi

export HOME="${HOME:-/root}"
case "${CP_KUBECTL:-k3s kubectl}" in
  "k3s kubectl") KUBECTL_COMMAND=(k3s kubectl) ;;
  kubectl) KUBECTL_COMMAND=(kubectl) ;;
  *) printf '%s\n' '{"action":"invalid","job":"failed","result":null}'; exit 2 ;;
esac
export KUBECONFIG="${CP_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
if [ ! -r "$KUBECONFIG" ]; then
  printf '%s\n' '{"action":"invalid","job":"failed","result":null}'
  exit 2
fi
CP_WORK_DIR="${CP_WORK_DIR:-$PWD}"
if ! mkdir -p -- "$CP_WORK_DIR" || ! chmod 700 -- "$CP_WORK_DIR"; then
  printf '%s\n' '{"action":"invalid","job":"failed","result":null}'
  exit 2
fi
cp_kubectl() { "${KUBECTL_COMMAND[@]}" "$@"; }
work=""
created_jobs=()
cleanup_login_secrets=0
job_state=failed
runner_line=""
pod_state=""

finish() {
  local exit_code=$?
  trap - EXIT
  set +e
  for job in "${created_jobs[@]}"; do
    namespace=tier-a-tests
    [ "$job" != "tier-a-committer-provisioning-${run}" ] || namespace=local-data
    cp_kubectl -n "$namespace" delete job "$job" --ignore-not-found >/dev/null 2>&1
  done
  if [ "$cleanup_login_secrets" -eq 1 ]; then
    cp_kubectl -n local-data delete secret tier-a-sample-committer --ignore-not-found \
      >/dev/null 2>&1
    cp_kubectl -n tier-a-tests delete secret tier-a-sample-committer --ignore-not-found \
      >/dev/null 2>&1
  fi
  [ -z "$work" ] || rm -rf -- "$work"
  emit_result
  exit "$exit_code"
}
trap finish EXIT
work="$CP_WORK_DIR/sample-commit-${run}"
mkdir -p -- "$work"
chmod 700 -- "$work"

new_password() {
  python3 - "$1" 2>/dev/null <<'PY'
import string
import sys

alphabet = string.ascii_letters + string.digits
with open("/dev/urandom", "rb") as random:
    while True:
        chars = []
        while len(chars) < 32:
            for byte in random.read(64):
                if byte < 248 and len(chars) < 32:
                    chars.append(alphabet[byte % 62])
        if any(c.islower() for c in chars) and any(c.isupper() for c in chars) and any(
            c.isdigit() for c in chars
        ):
            break
with open(sys.argv[1], "w", encoding="ascii") as target:
    target.write("".join(chars))
PY
}

wait_for_job() {
  local namespace="$1" job="$2" timeout="$3" started="$SECONDS" status
  while (( SECONDS - started < timeout )); do
    status="$(
      cp_kubectl -n "$namespace" get job "$job" -o json 2>/dev/null |
        python3 -c '
import json
import sys
try:
    status = json.load(sys.stdin).get("status", {})
except (ValueError, AttributeError):
    print("pending")
    raise SystemExit
conditions = status.get("conditions", [])
if status.get("succeeded", 0):
    print("succeeded")
elif status.get("failed", 0) or any(
    item.get("type") == "Failed" and item.get("status") == "True"
    for item in conditions
):
    print("failed")
else:
    print("pending")
' || printf 'pending'
    )"
    case "$status" in
      succeeded) return 0 ;;
      failed) return 1 ;;
      *) sleep 5 ;;
    esac
  done
  return 2
}

# Prints a content-free summary of the newest pod of a job that did not succeed: the pod phase,
# the waiting or terminated reason of each container and the reasons of the warning events of
# the pod and the job, or no-pod when the job has no pod. Messages are never printed.
job_pod_state() {
  local namespace="$1" job="$2"
  cp_kubectl -n "$namespace" get pods -l "job-name=$job" -o json >"$work/pods.json" \
    2>/dev/null || true
  cp_kubectl -n "$namespace" get events -o json >"$work/events.json" 2>/dev/null || true
  python3 - "$job" "$work/pods.json" "$work/events.json" <<'PY' || true
import json
import re
import sys

job, pods_file, events_file = sys.argv[1:4]
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
REASON = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,62}$")


def items(path):
    try:
        with open(path, encoding="utf-8") as file:
            value = json.load(file).get("items", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def safe(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else "other"


pods = items(pods_file)
if not pods:
    print("no-pod")
    raise SystemExit
pod = max(pods, key=lambda item: str((item.get("metadata") or {}).get("creationTimestamp", "")))
status = pod.get("status") or {}
parts = [safe(status.get("phase"), REASON)]
for key in ("initContainerStatuses", "containerStatuses"):
    for container in status.get(key) or []:
        if not isinstance(container, dict):
            continue
        name = safe(container.get("name"), NAME)
        state = container.get("state") or {}
        if isinstance(state.get("waiting"), dict):
            parts.append(f"{name}:waiting:{safe(state['waiting'].get('reason'), REASON)}")
        elif isinstance(state.get("terminated"), dict):
            terminated = state["terminated"]
            code = terminated.get("exitCode")
            code = str(code) if isinstance(code, int) else "other"
            parts.append(f"{name}:terminated:{safe(terminated.get('reason'), REASON)}:{code}")
        elif isinstance(state.get("running"), dict):
            parts.append(f"{name}:running")
names = {(pod.get("metadata") or {}).get("name"), job}
reasons = sorted(
    {
        safe(event.get("reason"), REASON)
        for event in items(events_file)
        if event.get("type") == "Warning" and (event.get("involvedObject") or {}).get("name") in names
    }
)
if reasons:
    parts.append("events:" + ":".join(reasons))
print(" ".join(parts)[:240])
PY
}

# Prints the content-free diagnostic line of a failed provisioning job (refusal code, step,
# error class and SQL error number, section 6.7) as a JSON result, or nothing when its log holds
# no such line.
provisioning_result() {
  local namespace="$1" job="$2" line
  line="$(cp_kubectl -n "$namespace" logs "job/$job" -c provision-committer --tail=5 2>/dev/null |
    grep -E '^[a-z:-]{1,60} step=[a-z_-]{1,40} error=[A-Za-z_]{1,60}( sql=[0-9]{1,10})?$' |
    tail -n 1 || true)"
  [ -n "$line" ] || return 0
  python3 - "$line" <<'PY'
import json
import sys

code, *fields = sys.argv[1].split(" ")
detail = dict(field.split("=", 1) for field in fields)
print(json.dumps({"outcome": "failed", "code": code, **detail}, separators=(",", ":")))
PY
}

replace_secret() {
  local namespace="$1"
  local file_key=password
  cp_kubectl -n "$namespace" create secret generic tier-a-sample-committer \
    --from-file="$file_key=$work/password" --dry-run=client -o yaml 2>/dev/null |
    cp_kubectl -n "$namespace" apply -f - >/dev/null 2>&1
  cp_kubectl -n "$namespace" label secret tier-a-sample-committer \
    critical-path/test-only=true --overwrite >/dev/null 2>&1
}

if [ "$action" = remove ]; then
  cp_kubectl -n local-data delete secret tier-a-sample-committer --ignore-not-found \
    >/dev/null 2>&1
  cp_kubectl -n tier-a-tests delete secret tier-a-sample-committer --ignore-not-found \
    >/dev/null 2>&1
  for job in \
    "tier-a-committer-provisioning-${run}" \
    "sample-commit-${run}-prepare" \
    "sample-commit-${run}-commit"; do
    namespace=tier-a-tests
    [ "$job" != "tier-a-committer-provisioning-${run}" ] || namespace=local-data
    cp_kubectl -n "$namespace" delete job "$job" --ignore-not-found >/dev/null 2>&1
  done
  job_state=removed
  exit 0
fi

if [ "$action" = login ]; then
  cleanup_login_secrets=1
  new_password "$work/password"
  replace_secret local-data
  replace_secret tier-a-tests
  job_name="tier-a-committer-provisioning-${run}"
  created_jobs+=("$job_name")
  cp_kubectl -n local-data create job --from=cronjob/tier-a-committer-provisioning \
    "$job_name" >/dev/null 2>&1
  if ! wait_for_job local-data "$job_name" 600; then
    runner_line="$(provisioning_result local-data "$job_name")"
    pod_state="$(job_pod_state local-data "$job_name")"
    exit 1
  fi
  cp_kubectl -n local-data delete secret tier-a-sample-committer --ignore-not-found \
    >/dev/null 2>&1
  cleanup_login_secrets=0
  job_state=complete
  exit 0
fi

job_name="sample-commit-${run}-${action}"
created_jobs+=("$job_name")
cp_kubectl -n tier-a-tests get cronjob sample-commit -o json \
  >"$work/cronjob.json" 2>/dev/null
python3 - "$work/cronjob.json" "$work/job.json" "$job_name" "$action" "$run" \
  "$decision_id" "$handoff_id" 2>/dev/null <<'PY'
import json
import sys

source, target, job_name, mode, run, decision_id, handoff_id = sys.argv[1:]
with open(source, encoding="utf-8") as file:
    cronjob = json.load(file)
job_template = cronjob["spec"]["jobTemplate"]
job = {
    "apiVersion": "batch/v1",
    "kind": "Job",
    "metadata": {
        "name": job_name,
        "namespace": "tier-a-tests",
        "labels": {"critical-path/test-run": run},
    },
    "spec": job_template["spec"],
}
pod = job["spec"]["template"]
pod.setdefault("metadata", {}).setdefault("labels", {})["critical-path/test-run"] = run
container = next(
    item for item in pod["spec"]["containers"] if item["name"] == "sample-commit"
)
container["args"] = [mode]
environment = {item["name"]: item for item in container["env"]}
environment["SAMPLE_COMMIT_RUN"]["value"] = run
environment["SAMPLE_COMMIT_DECISION_ID"]["value"] = decision_id
environment["SAMPLE_COMMIT_HANDOFF_ID"]["value"] = handoff_id
with open(target, "w", encoding="utf-8") as file:
    json.dump(job, file, separators=(",", ":"))
PY
cp_kubectl -n tier-a-tests create -f "$work/job.json" >/dev/null 2>&1

wait_status=0
wait_for_job tier-a-tests "$job_name" 300 || wait_status=$?
pod_name="$(cp_kubectl -n tier-a-tests get pods -l "job-name=$job_name" \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
if [ -n "$pod_name" ]; then
  runner_line="$(cp_kubectl -n tier-a-tests logs "$pod_name" -c sample-commit \
    2>/dev/null || true)"
fi
if [ "$wait_status" -eq 0 ]; then
  job_state=complete
else
  job_state=failed
  pod_state="$(job_pod_state tier-a-tests "$job_name")"
  exit 1
fi
