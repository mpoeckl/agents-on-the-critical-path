#!/usr/bin/env bash
# One-time setup of the Tier B prerequisites (nested Azure Local) in the test subscription.
# Run it once in Azure Cloud Shell (Bash) as an owner of the test subscription, after
# scripts/bootstrap-test-subscription.sh.
#
# What it changes, and nothing else:
# - registers the resource providers of the nested Azure Local deployment and of AKS on
#   Azure Local, including Microsoft.KubernetesRuntime, the provider of the load balancer
#   extension (subscription level; registering a registered provider changes nothing);
# - reads the object IDs of two Microsoft service principals of the tenant, which the test
#   identity cannot read from the directory: the Azure Local resource provider and the
#   Kubernetes runtime application of the load balancer extension;
# - stores both object IDs as tags of the test resource group, where the Tier B commands
#   read them.
#
# Usage:
#   bash scripts/bootstrap-tier-b.sh --subscription <id> [--resource-group rg-critical-path-test]

set -euo pipefail

SUBSCRIPTION=""
RESOURCE_GROUP="rg-critical-path-test"
# Application IDs of the Microsoft applications, as Microsoft documents them for the Azure
# Local deployment template and for the load balancer extension of AKS on Azure Local.
AZURE_LOCAL_APP_ID="1412d89f-b8a8-4111-b4fd-e82905cbd85d"
KUBERNETES_RUNTIME_APP_ID="087fca6e-4606-4d41-b3f6-5ebdf75b8b4c"

while [ $# -gt 0 ]; do
  case "$1" in
    --subscription) SUBSCRIPTION="$2"; shift 2 ;;
    --resource-group) RESOURCE_GROUP="$2"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done
[ -n "$SUBSCRIPTION" ] || { echo "--subscription is required"; exit 1; }

az account set --subscription "$SUBSCRIPTION"
az group show --name "$RESOURCE_GROUP" --output none

# The providers that /azure tier-b-up checks before it changes anything.
for ns in Microsoft.HybridCompute Microsoft.GuestConfiguration Microsoft.HybridConnectivity \
  Microsoft.AzureStackHCI Microsoft.Kubernetes Microsoft.KubernetesConfiguration \
  Microsoft.ExtendedLocation Microsoft.ResourceConnector Microsoft.HybridContainerService \
  Microsoft.Attestation Microsoft.Storage Microsoft.Insights Microsoft.EdgeMarketplace \
  Microsoft.KubernetesRuntime; do
  echo "Registering $ns"
  az provider register --namespace "$ns" --wait --output none
done

# Prints the object ID of the service principal of an application in this tenant. A newly
# registered resource provider can take a moment to appear in the directory.
object_id() {
  local app_id="$1" id="" attempt
  for attempt in 1 2 3 4 5 6; do
    id=$(az ad sp list --filter "appId eq '$app_id'" --query "[0].id" -o tsv 2>/dev/null || true)
    if [[ "$id" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
      printf '%s\n' "$id"
      return 0
    fi
    echo "Waiting for the service principal of $app_id (attempt $attempt of 6)" >&2
    sleep "${BOOTSTRAP_RETRY_SECONDS:-20}"
  done
  echo "The service principal of $app_id was not found in the tenant." >&2
  return 1
}

echo "Reading the object IDs of the Azure Local and Kubernetes runtime service principals"
AZURE_LOCAL_OBJECT_ID=$(object_id "$AZURE_LOCAL_APP_ID")
KUBERNETES_RUNTIME_OBJECT_ID=$(object_id "$KUBERNETES_RUNTIME_APP_ID")

echo "Storing them as tags of $RESOURCE_GROUP"
az group update --name "$RESOURCE_GROUP" \
  --set "tags.cpAzureLocalProviderObjectId=$AZURE_LOCAL_OBJECT_ID" \
  "tags.cpKubernetesRuntimeObjectId=$KUBERNETES_RUNTIME_OBJECT_ID" \
  --output none
echo "Done. The Tier B prerequisites are in place."
