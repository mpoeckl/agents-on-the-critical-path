#!/usr/bin/env bash
set -euo pipefail

command="${1:-}"
if [ "$#" -gt 0 ]; then
  shift
fi
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$script_dir/.." && pwd)"

case "$command" in
  model-profile-tests)
    [ "$#" -eq 0 ] || {
      echo "Usage: scripts/models.sh model-profile-tests"
      exit 1
    }
    if ! command -v uv > /dev/null 2>&1; then
      uv_venv="${TMPDIR:-/tmp}/uv"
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
    arguments=("$@")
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
        *) echo "Usage: scripts/models.sh evaluate-agents [--cases <id>[,<id>...]] [--repeats <1-5>] [--trace]"; exit 1 ;;
      esac
    done
    if ! command -v uv > /dev/null 2>&1; then
      uv_venv="${TMPDIR:-/tmp}/uv"
      python3 -m venv "$uv_venv"
      "$uv_venv/bin/pip" install --quiet uv
      export PATH="$uv_venv/bin:$PATH"
    fi
    cd "$root"
    log_directory="${TMPDIR:-/tmp}"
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

  model-trial|model-digests)
    tag="${1:-}"
    [[ "$tag" =~ ^[0-9a-z][0-9a-z._-]{0,40}$ ]] && [ "$#" -ge 2 ] || {
      echo "Usage: scripts/models.sh $command <ollama-image-tag> <model> [<model> ...]"
      exit 1
    }
    shift
    for model in "$@"; do
      [[ "$model" =~ ^[a-z0-9][a-z0-9._-]{0,63}(:[a-z0-9][a-z0-9._-]{0,63})?$ ]] || {
        echo "Invalid model name."
        exit 1
      }
    done
    name="$command-$$"
    docker pull -q "ollama/ollama:${tag}" > /dev/null
    if [ "$command" = model-trial ]; then
      docker run -d --rm --name "$name" -e OLLAMA_DEBUG=0 -e OLLAMA_NUM_PARALLEL=1 \
        -p 127.0.0.1:11434:11434 "ollama/ollama:${tag}" > /dev/null
    else
      docker run -d --rm --name "$name" -e OLLAMA_DEBUG=0 \
        -p 127.0.0.1:11434:11434 "ollama/ollama:${tag}" > /dev/null
    fi
    trap 'docker rm -f "$name" > /dev/null 2>&1 || true' EXIT
    for _ in $(seq 1 60); do
      curl -fsS http://127.0.0.1:11434/api/version > /dev/null 2>&1 && break
      sleep 2
    done
    if [ "$command" = model-trial ]; then
      echo "Ollama $(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version), $(nproc) vCPUs"
      echo
      cd "$root"
      MODEL_TRIAL_PROMPT_FILE="$root/config/agents/prompts/hello-explorer-v1.txt" \
        python3 "$script_dir/model_trial.py" "$@"
    else
      echo '```text'
      echo "Image: $(docker image inspect --format '{{index .RepoDigests 0}}' "ollama/ollama:${tag}")"
      echo "Version: $(curl -fsS http://127.0.0.1:11434/api/version | jq -r .version)"
      for model in "$@"; do
        status=$(curl -fsS --max-time 900 http://127.0.0.1:11434/api/pull \
          -d "{\"model\": \"${model}\", \"stream\": false}" | jq -r '.status // "failed"')
        echo "Pull ${model}: ${status}"
      done
      curl -fsS http://127.0.0.1:11434/api/tags | jq -r '.models[]
        | "\(.name) sha256:\(.digest) size=\(.size) format=\(.details.format) quantisation=\(.details.quantization_level) parameters=\(.details.parameter_size) family=\(.details.family)"'
      echo '```'
    fi
    ;;

  *)
    echo "Usage: scripts/models.sh <model-digests|model-profile-tests|model-trial|evaluate-agents> [args]"
    exit 1
    ;;
esac
