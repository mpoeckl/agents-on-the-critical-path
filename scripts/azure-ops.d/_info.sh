#!/usr/bin/env bash
# shellcheck shell=bash

cp_info() {
  local op="${1:-}" rg="${AZURE_RESOURCE_GROUP:-}" r s d
  local -a words=(_ "$@")
  case "$op" in
    whoami)
      echo '```text'
      az account show --query "{state:state, user:user.type}" -o table
      echo "Resource group: ${rg:-not set}"
      echo '```'
      ;;
    quota)
      [ "${#words[@]}" -ge 3 ] || { echo "Usage: ./deploy.sh info quota <region> [<region> ...]"; return 2; }
      for r in "${words[@]:2}"; do
        [[ "$r" =~ ^[a-z0-9]{3,30}$ ]] || { echo "Invalid region: $r"; return 2; }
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
      [[ "$r" =~ ^[a-z0-9]{3,30}$ ]] && [ "${#words[@]}" -ge 4 ] || {
        echo "Usage: ./deploy.sh info skus <region> <size> [<size> ...]"; return 2;
      }
      echo "| Size | vCPUs | Memory (GB) | Trusted launch | Generations | Restrictions |"
      echo "| --- | --- | --- | --- | --- | --- |"
      for s in "${words[@]:3}"; do
        [[ "$s" =~ ^Standard_[A-Za-z0-9_]{2,40}$ ]] || { echo "Invalid size: $s"; return 2; }
        az vm list-skus -l "$r" --size "$s" --resource-type virtualMachines -o json | jq -r --arg s "$s" '
          [.[] | select(.name == $s)] | if length == 0 then "| \($s) | | | | | not offered |" else .[0] |
          (reduce (.capabilities // [])[] as $c ({}; .[$c.name] = $c.value)) as $cap |
          "| \(.name) | \($cap.vCPUs // "") | \($cap.MemoryGB // "") | \(if $cap.TrustedLaunchDisabled == "True" then "no" else "yes" end) | \($cap.HyperVGenerations // "") | \([.restrictions[]?.reasonCode] | unique | join(", ")) |" end'
      done
      ;;
    models)
      r="${words[2]:-}"
      [[ "$r" =~ ^[a-z0-9]{3,30}$ ]] || { echo "Usage: ./deploy.sh info models <region>"; return 2; }
      az cognitiveservices model list -l "$r" -o json | jq -r '
        [.[] | select(.kind == "OpenAI") | .model
         | select(.name | test("mini|nano|embedding"; "i"))
         | "- \(.name) \(.version) (\([.skus[]?.name] | join(", ")))"]
        | unique | .[0:100][]'
      ;;
    rg)
      [ -n "$rg" ] || { echo "AZURE_RESOURCE_GROUP is not set."; return 2; }
      echo '```text'
      az resource list -g "$rg" --query "[].{name:name, type:type, location:location}" -o table
      echo '```'
      ;;
    deployments)
      [ -n "$rg" ] || { echo "AZURE_RESOURCE_GROUP is not set."; return 2; }
      echo '```text'
      az deployment group list -g "$rg" --query "[].{name:name, state:properties.provisioningState, time:properties.timestamp}" -o table
      echo '```'
      for d in $(az deployment group list -g "$rg" --query "[?properties.provisioningState=='Failed'].name" -o tsv); do
        echo
        echo "Errors of ${d}:"
        az deployment operation group list -g "$rg" -n "$d" -o json |
          jq -r '[.[] | select(.properties.provisioningState == "Failed")
            | ((.properties.statusMessage | objects | .error) // {})
            | (.message, (.details[]? | .message, (.details[]? | .message)))]
            | map(select(type == "string" and length > 0)) | unique | .[0:30][]' |
          sed -u -E 's/[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}/<id>/g; s/^/- /'
      done
      ;;
    *) echo "Unknown information command."; return 2 ;;
  esac
}
