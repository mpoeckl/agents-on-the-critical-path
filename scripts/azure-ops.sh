#!/usr/bin/env bash
# Allowlisted Azure operations of the build, called by the "Azure operations" workflow.
# The only input is the first line of a comment of the repository owner; anything outside
# the allowlist is refused. The current operations are read-only on Azure; deployment, test
# and teardown operations are added here, so that the workflow itself stays unchanged.
# model-digests pulls container images and models only on the runner, for pinning.
set -euo pipefail

input="${1:-}"
line="${input%%$'\n'*}"
line="${line//$'\r'/}"
read -r -a words <<< "$line"
op="${words[1]:-help}"
rg="${AZURE_RESOURCE_GROUP:-}"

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
- `/azure skus <region> <size> [<size> ...]`: availability and restrictions of VM sizes
- `/azure models <region>`: small Azure OpenAI models (mini, nano) and embedding models available in the region
- `/azure rg`: resources in the test resource group
- `/azure deployments`: deployments in the test resource group, with the errors of failed ones
- `/azure model-digests <ollama-image-tag> <model> [<model> ...]`: pulls the Ollama image and the models on the runner (nothing on Azure) and prints their digests, for pinning in the inner loop and the model register
- `/azure model-profile-tests`: starts the pinned Tier 0 model on the runner, runs its client profile tests and removes the model container and volume (nothing on Azure)
EOF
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
        .[] | select(.name.value | test("^(cores|standardDS?v[56]Family|standardDDS?v[56]Family|standardES?v[56]Family|standardEDS?v[56]Family|standardBS?v2Family|standardBasv2Family|standardNC[A-Za-z0-9]*Family|standardNV[A-Za-z0-9]*Family)$"; "i"))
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
    echo "| Size | vCPUs | Memory (GB) | Restrictions |"
    echo "| --- | --- | --- | --- |"
    for s in "${words[@]:3}"; do
      size_ok "$s" || { echo "Invalid size: $s"; exit 1; }
      az vm list-skus -l "$r" --size "$s" --resource-type virtualMachines -o json | jq -r --arg s "$s" '
        [.[] | select(.name == $s)] | if length == 0 then "| \($s) | | | not offered |" else .[0] |
        "| \(.name) | \([.capabilities[] | select(.name == "vCPUs") | .value][0] // "") | \([.capabilities[] | select(.name == "MemoryGB") | .value][0] // "") | \([.restrictions[]?.reasonCode] | unique | join(", ")) |" end'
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
      az deployment operation group list -g "$rg" -n "$d" \
        --query "[?properties.provisioningState=='Failed'].properties.statusMessage.error.message | [0:20]" -o tsv \
        | sed 's/^/- /'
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
    echo "Unknown command. Use \`/azure help\`."
    exit 1
    ;;
esac
