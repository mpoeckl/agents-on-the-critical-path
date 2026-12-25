#!/usr/bin/env bash
# Allowlisted Azure operations of the build, called by the "Azure operations" workflow.
# The only input is the first line of a comment of the repository owner; an operation is
# allowlisted only when a matching command file exists. Resource changes are documented per
# command, so the workflow itself stays unchanged.
# model-digests pulls container images and models only on the runner, for pinning.
set -euo pipefail

input="${1:-}"
line="${input%%$'\n'*}"
line="${line//$'\r'/}"
read -r -a words <<< "$line"
op="${words[1]:-help}"
rg="${AZURE_RESOURCE_GROUP:-}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/azure-ops.d/lib.sh"
cp_command_start "$op" "${words[*]:1}"

if [ "${CP_DISPATCH:-0}" = 1 ]; then
  continuation="${CP_CONTINUATION:-}"
  origin="${CP_ORIGIN:-}"
  if [ "$input" != "$line" ] || [ "${words[0]:-}" != /azure ] ||
    [[ ! "$op" =~ ^(tier-b-up|tier-b-site-up|tier-b-down)$ ]] ||
    [[ ! "$continuation" =~ ^[1-9][0-9]*$ ]] ||
    [[ ! "$origin" =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*#issuecomment-[1-9][0-9]*$ ]]; then
    echo "InvalidDispatch"
    exit 1
  fi
fi

region_ok() { [[ "$1" =~ ^[a-z0-9]{3,30}$ ]]; }
size_ok() { [[ "$1" =~ ^Standard_[A-Za-z0-9_]{2,40}$ ]]; }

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
- `/azure model-digests <ollama-image-tag> <model> [<model> ...]`: pulls the Ollama image and the models on the runner (nothing on Azure) and prints their digests, for pinning in the inner loop and the model register
- `/azure model-profile-tests`: starts the pinned Tier 0 model on the runner, runs its client profile tests and removes the model container and volume (nothing on Azure)
- `/azure evaluate-agents`: runs the hello-v1 agent evaluation on the runner, reports its gate, measures, run time and report file (nothing on Azure)
- `/azure model-trial <ollama-image-tag> <model> [<model> ...]`: compares candidate models on the runner (nothing on Azure) with the probes of the client profile tests and a first agent tool call, five times each at the default temperature and at 0, and prints pass counts, latency, output speed and digests, to choose a model before it enters the model register
EOF
    printf '\nDeployment, test and removal\n\n'
    for command_file in "$script_dir"/azure-ops.d/*.sh; do
      [ -f "$command_file" ] || continue
      [ "$(basename "$command_file")" = "lib.sh" ] && continue
      usage="$(awk '/^# Usage: / {sub(/^# Usage: /, ""); print; exit}' "$command_file")"
      purpose="$(awk '/^# Usage: / {getline; sub(/^# /, ""); print; exit}' "$command_file")"
      [ -n "$usage" ] && printf -- '- `%s`: %s\n' "$usage" "$purpose"
    done
    ;;

  whoami)
    echo '```text'
    az account show --query "{state:state, user:user.type}" -o table
    echo "Resource group: ${rg:-not set}"
    echo '```'
    ;;

  quota)
    [ "${#words[@]}" -ge 3 ] || { echo "Usage: /azure quota <region> [<region> ...]"; exit 1; }
    for r in "${words[@]:2}"; do
      region_ok "$r" || { echo "Invalid region: $r"; exit 1; }
      echo "### $r"
      echo
      echo "| VM family | Used | Limit |"
      echo "| --- | --- | --- |"
      az vm list-usage -l "$r" -o json | jq -r '
        .[] | select(.name.value | test("^(cores|standardDS?v[56]Family|standardDDS?v[56]Family|standardES?v[56]Family|standardEDS?v[56]Family|standardBS?v2Family|standardBasv2Family|standardNC[A-Za-z0-9_]*Family|standardNV[A-Za-z0-9_]*Family)$"; "i"))
        | "| \(.localName) | \(.currentValue) | \(.limit) |"'
      echo
      echo "| Azure OpenAI quota | Used | Limit |"
      echo "| --- | --- | --- |"
      (az cognitiveservices usage list -l "$r" -o json 2>/dev/null || echo '[]') | jq -r '
        [.[] | select(.limit > 0)
         | select(.name.value | test("^OpenAI\\.(GlobalStandard|DataZoneStandard)\\..*(mini|nano|embedding)"; "i"))]
        | .[0:40][] | "| \(.name.value) | \(.currentValue) | \(.limit) |"'
      echo
    done
    ;;

  skus)
    r="${words[2]:-}"
    region_ok "$r" && [ "${#words[@]}" -ge 4 ] || { echo "Usage: /azure skus <region> <size> [<size> ...]"; exit 1; }
    echo "| Size | vCPUs | Memory (GB) | Trusted launch | Generations | Restrictions |"
    echo "| --- | --- | --- | --- | --- | --- |"
    for s in "${words[@]:3}"; do
      size_ok "$s" || { echo "Invalid size: $s"; exit 1; }
      # A size without trusted launch reports the capability TrustedLaunchDisabled as True.
      az vm list-skus -l "$r" --size "$s" --resource-type virtualMachines -o json | jq -r --arg s "$s" '
        [.[] | select(.name == $s)] | if length == 0 then "| \($s) | | | | | not offered |" else .[0] |
        (reduce (.capabilities // [])[] as $c ({}; .[$c.name] = $c.value)) as $cap |
        "| \(.name) | \($cap.vCPUs // "") | \($cap.MemoryGB // "") | \(if $cap.TrustedLaunchDisabled == "True" then "no" else "yes" end) | \($cap.HyperVGenerations // "") | \([.restrictions[]?.reasonCode] | unique | join(", ")) |" end'
    done
    ;;

  models)
    r="${words[2]:-}"
    region_ok "$r" || { echo "Usage: /azure models <region>"; exit 1; }
    az cognitiveservices model list -l "$r" -o json | jq -r '
      [.[] | select(.kind == "OpenAI") | .model
       | select(.name | test("mini|nano|embedding"; "i"))
       | "- \(.name) \(.version) (\([.skus[]?.name] | join(", ")))"]
      | unique | .[0:100][]'
    ;;

  rg)
    [ -n "$rg" ] || { echo "The repository variable AZURE_RESOURCE_GROUP is not set."; exit 1; }
    echo '```text'
    az resource list -g "$rg" --query "[].{name:name, type:type, location:location}" -o table
    echo '```'
    ;;

  deployments)
    [ -n "$rg" ] || { echo "The repository variable AZURE_RESOURCE_GROUP is not set."; exit 1; }
    echo '```text'
    az deployment group list -g "$rg" --query "[].{name:name, state:properties.provisioningState, time:properties.timestamp}" -o table
    echo '```'
    for d in $(az deployment group list -g "$rg" --query "[?properties.provisioningState=='Failed'].name" -o tsv); do
      echo
      echo "Errors of ${d}:"
      # Messages of failed operations with two levels of inner errors (preflight validation
      # reports its cause only there); GUIDs are replaced.
      az deployment operation group list -g "$rg" -n "$d" -o json |
        jq -r '[.[] | select(.properties.provisioningState == "Failed")
          | ((.properties.statusMessage | objects | .error) // {})
          | (.message, (.details[]? | .message, (.details[]? | .message)))]
          | map(select(type == "string" and length > 0)) | unique | .[0:30][]' |
        sed -u -E 's/[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}/<id>/g; s/^/- /'
    done
    ;;

  model-profile-tests)
    [ "${#words[@]}" -eq 2 ] || {
      echo "Usage: /azure model-profile-tests"
      exit 1
    }
    root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    if ! command -v uv > /dev/null 2>&1; then
      uv_venv="${RUNNER_TEMP:-/tmp}/uv"
      python3 -m venv "$uv_venv"
      "$uv_venv/bin/pip" install --quiet uv
      export PATH="$uv_venv/bin:$PATH"
    fi
    cd "$root"
    uv sync --python 3.12
    cleanup_model() {
      MSSQL_SA_PASSWORD=unused docker compose --project-name critical-path-inner-loop \
        --env-file /dev/null --profile model -f "$root/deploy/inner-loop/compose.yaml" \
        rm --force --stop model > /dev/null 2>&1 || true
      docker volume rm critical-path-inner-loop_model-data > /dev/null 2>&1 || true
    }
    trap cleanup_model EXIT
    pull_started=$SECONDS
    if uv run bash scripts/inner-loop.sh model; then
      pull_status=0
    else
      pull_status=$?
    fi
    echo "Model pull and startup time: $((SECONDS - pull_started)) seconds"
    if [ "$pull_status" -ne 0 ]; then
      echo "Model profile test time: not run because model setup failed"
      model_id="$(MSSQL_SA_PASSWORD=unused docker compose --project-name critical-path-inner-loop \
        --env-file /dev/null --profile model -f "$root/deploy/inner-loop/compose.yaml" ps -q model)"
      if [ -n "$model_id" ]; then
        echo
        echo "Last lines of the model server log:"
        echo '```text'
        docker logs --tail 40 "$model_id" 2>&1 | cut -c1-300
        echo '```'
      fi
      exit "$pull_status"
    fi
    test_started=$SECONDS
    MODEL_REQUIRED=1 uv run pytest -m model -q -rA tests/models
    echo "Model profile test time: $((SECONDS - test_started)) seconds"
    ;;

  evaluate-agents)
    arguments=("${words[@]:2}")
    cases_seen=false
    repeats_seen=false
    trace_seen=false
    index=0
    while [ "$index" -lt "${#arguments[@]}" ]; do
      case "${arguments[index]}" in
        --cases)
          [ "$cases_seen" = false ] && [ "$((index + 1))" -lt "${#arguments[@]}" ] || { echo "Invalid cases."; exit 1; }
          cases_seen=true
          cases="${arguments[index+1]}"
          IFS=, read -r -a case_ids <<< "$cases"
          [ "${#case_ids[@]}" -gt 0 ] && [ "${#case_ids[@]}" -le 8 ] &&
            [[ "$cases" != ,* && "$cases" != *, && "$cases" != *,,* ]] || { echo "Invalid cases."; exit 1; }
          for case_id in "${case_ids[@]}"; do
            [[ "$case_id" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || { echo "Invalid case ID."; exit 1; }
          done
          index=$((index + 2)) ;;
        --repeats)
          [ "$repeats_seen" = false ] && [ "$((index + 1))" -lt "${#arguments[@]}" ] || { echo "Invalid repeats."; exit 1; }
          repeats_seen=true
          [[ "${arguments[index+1]}" =~ ^[1-5]$ ]] || { echo "Invalid repeats."; exit 1; }
          index=$((index + 2)) ;;
        --trace)
          [ "$trace_seen" = false ] || { echo "Duplicate trace option."; exit 1; }
          trace_seen=true
          index=$((index + 1)) ;;
        *) echo "Usage: /azure evaluate-agents [--cases <id>[,<id>...]] [--repeats <1-5>] [--trace]"; exit 1 ;;
      esac
    done
    root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    if ! command -v uv > /dev/null 2>&1; then
      uv_venv="${RUNNER_TEMP:-/tmp}/uv"
      python3 -m venv "$uv_venv"
      "$uv_venv/bin/pip" install --quiet uv
      export PATH="$uv_venv/bin:$PATH"
    fi
    cd "$root"
    log_directory="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
    mkdir -p "$log_directory"
    setup_log="$(mktemp "$log_directory/evaluate-agents-setup.XXXXXX.log")"
    if uv sync --python 3.12 >"$setup_log" 2>&1; then
      rm -f "$setup_log"
    else
      setup_status=$?
      tail -n 40 "$setup_log"
      rm -f "$setup_log"
      exit "$setup_status"
    fi
    echo '<details><summary>Agent evaluation</summary>'
    echo
    set +e
    bash scripts/evaluate-agents.sh "${arguments[@]}"
    evaluation_status=$?
    set -e
    echo
    echo '</details>'
    exit "$evaluation_status"
    ;;

  model-trial)
    tag="${words[2]:-}"
    [[ "$tag" =~ ^[0-9a-z][0-9a-z._-]{0,40}$ ]] && [ "${#words[@]}" -ge 4 ] || {
      echo "Usage: /azure model-trial <ollama-image-tag> <model> [<model> ...]"
      exit 1
    }
    for m in "${words[@]:3}"; do
      [[ "$m" =~ ^[a-z0-9][a-z0-9._-]{0,63}(:[a-z0-9][a-z0-9._-]{0,63})?$ ]] || { echo "Invalid model name."; exit 1; }
    done
    root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    name="model-trial-$$"
    docker pull -q "ollama/ollama:${tag}" > /dev/null
    docker run -d --rm --name "$name" -e OLLAMA_DEBUG=0 -e OLLAMA_NUM_PARALLEL=1 \
      -p 127.0.0.1:11434:11434 "ollama/ollama:${tag}" > /dev/null
    trap 'docker rm -f "$name" > /dev/null 2>&1 || true' EXIT
    for _ in $(seq 1 60); do
      curl -fsS http://127.0.0.1:11434/api/version > /dev/null 2>&1 && break
      sleep 2
    done
    echo "Ollama $(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version), $(nproc) vCPUs"
    echo
    trial="${RUNNER_TEMP:-/tmp}/model_trial.py"
    cat > "$trial" <<'PY'
"""Compare candidate inner-loop models on the client profile probes (standard library only)."""

import json
import os
import re
import statistics
import sys
import time
from http.client import HTTPConnection

_ENDPOINT_HOST = "127.0.0.1"
_ENDPOINT_PORT = int(os.environ.get("MODEL_TRIAL_PORT", "11434"))
_REPEATS = int(os.environ.get("MODEL_TRIAL_REPEATS", "5"))
_MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}(:[a-z0-9][a-z0-9._-]{0,63})?\Z")

_LOOKUP = {
    "type": "function",
    "function": {
        "name": "lookup",
        "description": "Look up the requested identifier.",
        "parameters": {
            "type": "object",
            "properties": {"identifier": {"type": "string", "pattern": "^item-[a-z0-9-]+$"}},
            "required": ["identifier"],
            "additionalProperties": False,
        },
    },
}
_OBJECT_IDS = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "minItems": 1,
    "maxItems": 10,
}
_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_reference_record",
            "description": "Read sample reference records; their content does not establish "
            "feasibility.",
            "parameters": {
                "type": "object",
                "properties": {"objectIds": _OBJECT_IDS},
                "required": ["objectIds"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "estimate_effort",
            "description": "Estimate the effort of named options of referenced records; an "
            "estimate does not establish feasibility.",
            "parameters": {
                "type": "object",
                "properties": {"objectIds": _OBJECT_IDS, "optionIds": _OBJECT_IDS},
                "required": ["objectIds", "optionIds"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_guidance",
            "description": "Search approved guidance; a result does not establish feasibility.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "minLength": 1, "maxLength": 200},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        },
    },
]
_NOMINATION = {
    "type": "object",
    "properties": {
        "nominations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "identifier": {"type": "string", "pattern": "^nom-[a-z0-9-]+$"},
                    "reasons": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["identifier", "reasons"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["nominations"],
    "additionalProperties": False,
}
_PROMPT = os.environ.get("MODEL_TRIAL_PROMPT_FILE", "config/agents/prompts/hello-explorer-v1.txt")


def _post(path: str, payload: dict[str, object], timeout: float) -> tuple[int, object, float]:
    started = time.monotonic()
    connection = HTTPConnection(_ENDPOINT_HOST, _ENDPOINT_PORT, timeout=timeout)
    try:
        connection.request(
            "POST", path, body=json.dumps(payload), headers={"Content-Type": "application/json"}
        )
        response = connection.getresponse()
        body = response.read()
        elapsed = time.monotonic() - started
        try:
            return response.status, json.loads(body), elapsed
        except ValueError:
            return response.status, None, elapsed
    finally:
        connection.close()


def _get(path: str) -> object:
    connection = HTTPConnection(_ENDPOINT_HOST, _ENDPOINT_PORT, timeout=10)
    try:
        connection.request("GET", path)
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


def _tool_calls(answer: object) -> list[tuple[str, object]]:
    try:
        message = answer["choices"][0]["message"]  # type: ignore[index]
        calls = message.get("tool_calls") or []
        result = []
        for call in calls:
            arguments = call["function"]["arguments"]
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            result.append((call["function"]["name"], parsed))
        return result
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return []


def _lookup_ok(answer: object) -> bool:
    calls = _tool_calls(answer)
    if len(calls) != 1 or calls[0][0] != "lookup" or not isinstance(calls[0][1], dict):
        return False
    arguments = calls[0][1]
    value = arguments.get("identifier")
    return (
        set(arguments) == {"identifier"}
        and isinstance(value, str)
        and re.fullmatch(r"item-[a-z0-9-]+", value) is not None
    )


def _agent_ok(answer: object) -> bool:
    calls = _tool_calls(answer)
    if not calls:
        return False
    for name, arguments in calls:
        if not isinstance(arguments, dict):
            return False
        if name in {"get_reference_record", "estimate_effort"}:
            ids = arguments.get("objectIds")
            if not isinstance(ids, list) or "ref-1001" not in ids:
                return False
            if name == "estimate_effort":
                options = arguments.get("optionIds")
                if not isinstance(options, list) or not options:
                    return False
            if set(arguments) - {"objectIds", "optionIds"}:
                return False
        elif name == "search_guidance":
            if not isinstance(arguments.get("text"), str) or set(arguments) - {"text", "limit"}:
                return False
        else:
            return False
    return True


def _nomination_ok(answer: object) -> bool:
    try:
        content = answer["choices"][0]["message"]["content"]  # type: ignore[index]
        value = json.loads(content)
    except (KeyError, IndexError, TypeError, ValueError):
        return False
    if not isinstance(value, dict) or set(value) != {"nominations"}:
        return False
    items = value["nominations"]
    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if not isinstance(item, dict) or set(item) != {"identifier", "reasons"}:
            return False
        if not isinstance(item["identifier"], str) or not re.fullmatch(
            r"nom-[a-z0-9-]+", item["identifier"]
        ):
            return False
        if not isinstance(item["reasons"], list) or any(
            not isinstance(reason, str) for reason in item["reasons"]
        ):
            return False
    return True


def _probes(prompt_text: str) -> list[tuple[str, dict[str, object], object]]:
    data = json.dumps(
        {
            "objectIds": ["ref-1001"],
            "trigger": {"sender": "sample-sender", "note": "Please find options for ref-1001."},
        }
    )
    return [
        (
            "tool-call",
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Call lookup exactly once with identifier item-example.",
                    }
                ],
                "tools": [_LOOKUP],
                "parallel_tool_calls": False,
                "max_tokens": 128,
            },
            _lookup_ok,
        ),
        (
            "agent-first-call",
            {
                "messages": [
                    {"role": "system", "content": prompt_text},
                    {"role": "user", "content": f"<data>{data}</data>"},
                ],
                "tools": _AGENT_TOOLS,
                "parallel_tool_calls": False,
                "max_tokens": 256,
            },
            _agent_ok,
        ),
        (
            "structured-output",
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Return one nomination with identifier nom-example and a "
                        "reasons array containing the string supported.",
                    }
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "nomination", "schema": _NOMINATION, "strict": True},
                },
                "max_tokens": 256,
            },
            _nomination_ok,
        ),
    ]


def _trial(model: str, prompt_text: str) -> None:
    started = time.monotonic()
    status, answer, _ = _post("/api/pull", {"model": model, "stream": False}, 1800)
    if status != 200 or not isinstance(answer, dict) or answer.get("status") != "success":
        detail = answer.get("error") if isinstance(answer, dict) else None
        print(f"| {model} | pull | | failed: HTTP {status} {str(detail or '')[:200]} | | |")
        return
    pull_seconds = time.monotonic() - started
    _post("/v1/chat/completions", {"model": model, "messages": [
        {"role": "user", "content": "Reply with the word ready."}], "max_tokens": 8}, 600)
    for name, payload, check in _probes(prompt_text):
        for temperature in (None, 0):
            passes = 0
            latencies: list[float] = []
            speeds: list[float] = []
            for _ in range(_REPEATS):
                body = dict(payload, model=model)
                if temperature is not None:
                    body["temperature"] = temperature
                status, answer, elapsed = _post("/v1/chat/completions", body, 600)
                latencies.append(elapsed)
                if status == 200 and check(answer):
                    passes += 1
                try:
                    tokens = answer["usage"]["completion_tokens"]  # type: ignore[index]
                    if elapsed > 0 and isinstance(tokens, int):
                        speeds.append(tokens / elapsed)
                except (KeyError, TypeError):
                    pass
            label = "default" if temperature is None else str(temperature)
            speed = f"{statistics.median(speeds):.1f}" if speeds else ""
            print(
                f"| {model} | {name} | {label} | {passes}/{_REPEATS} | "
                f"{statistics.median(latencies):.1f} | {speed} |"
            )
    print(f"| {model} | pull time | | {pull_seconds:.0f} s | | |")


def main() -> int:
    models = sys.argv[1:]
    if not models or any(not _MODEL.fullmatch(model) for model in models):
        print("Usage: model_trial.py <model> [<model> ...]", file=sys.stderr)
        return 2
    with open(_PROMPT, encoding="utf-8") as handle:
        prompt_text = handle.read()
    print("| Model | Probe | Temperature | Passed | Median seconds | Output tokens per second |")
    print("| --- | --- | --- | --- | --- | --- |")
    for model in models:
        _trial(model, prompt_text)
    print()
    print("Digests:")
    print()
    tags = _get("/api/tags")
    for item in tags.get("models", []) if isinstance(tags, dict) else []:
        details = item.get("details") or {}
        print(
            f"- {item.get('name')} sha256:{item.get('digest')} size={item.get('size')} "
            f"format={details.get('format')} quantisation={details.get('quantization_level')} "
            f"parameters={details.get('parameter_size')} family={details.get('family')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY
    MODEL_TRIAL_PROMPT_FILE="$root/config/agents/prompts/hello-explorer-v1.txt" \
      python3 "$trial" "${words[@]:3}"
    ;;

  model-digests)
    tag="${words[2]:-}"
    [[ "$tag" =~ ^[0-9a-z][0-9a-z._-]{0,40}$ ]] && [ "${#words[@]}" -ge 4 ] || {
      echo "Usage: /azure model-digests <ollama-image-tag> <model> [<model> ...]"
      exit 1
    }
    for m in "${words[@]:3}"; do
      [[ "$m" =~ ^[a-z0-9][a-z0-9._-]{0,63}(:[a-z0-9][a-z0-9._-]{0,63})?$ ]] || { echo "Invalid model name."; exit 1; }
    done
    name="model-digests-$$"
    docker pull -q "ollama/ollama:${tag}" > /dev/null
    docker run -d --rm --name "$name" -e OLLAMA_DEBUG=0 -p 127.0.0.1:11434:11434 "ollama/ollama:${tag}" > /dev/null
    trap 'docker rm -f "$name" > /dev/null 2>&1 || true' EXIT
    for _ in $(seq 1 60); do
      curl -fsS http://127.0.0.1:11434/api/version > /dev/null 2>&1 && break
      sleep 2
    done
    echo '```text'
    echo "Image: $(docker image inspect --format '{{index .RepoDigests 0}}' "ollama/ollama:${tag}")"
    echo "Version: $(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)"
    for m in "${words[@]:3}"; do
      status=$(curl -fsS --max-time 900 http://127.0.0.1:11434/api/pull \
        -d "{\"model\": \"${m}\", \"stream\": false}" | jq -r '.status // "failed"')
      echo "Pull ${m}: ${status}"
    done
    curl -fsS http://127.0.0.1:11434/api/tags | jq -r '.models[]
      | "\(.name) sha256:\(.digest) size=\(.size) format=\(.details.format) quantisation=\(.details.quantization_level) parameters=\(.details.parameter_size) family=\(.details.family)"'
    echo '```'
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
