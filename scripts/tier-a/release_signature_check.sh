#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

# The Azure Arc Flux configuration creates OCIRepository release-release-check in release-check.
source_json="$(k3s kubectl get ocirepository release-release-check -n release-check -o json 2>/dev/null || printf '{}')"
kustomization_json="$(k3s kubectl get kustomization workload -n release-check -o json 2>/dev/null || printf '{}')"
marker_json="$(k3s kubectl get configmap release-marker -n release-check -o json 2>/dev/null || printf '{}')"

jq -cn \
  --argjson marker "$(jq -c '.data.version // null' <<<"$marker_json")" \
  --argjson applied "$(jq -c '.status.lastAppliedRevision // null' <<<"$kustomization_json")" \
  --argjson ready "$(jq -c '[.status.conditions[]? | select(.type == "Ready") | .status][0] // null' <<<"$source_json")" \
  --argjson reason "$(jq -c '[.status.conditions[]? | select(.type == "Ready") | .reason][0] // null' <<<"$source_json")" \
  --argjson verified "$(jq -c '[.status.conditions[]? | select(.type == "SourceVerified") | .status][0] // null' <<<"$source_json")" \
  '{marker:$marker,applied:$applied,ready:$ready,reason:$reason,verified:$verified}'
