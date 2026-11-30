#!/usr/bin/env bash
# Allowlisted Azure operations of the build, called by the "Azure operations" workflow.
# The only input is the first line of a comment of the repository owner; anything outside
# the allowlist is refused. The current operations are read-only; deployment, test and
# teardown operations are added here, so that the workflow itself stays unchanged.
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

  *)
    echo "Unknown command. Use \`/azure help\`."
    exit 1
    ;;
esac
