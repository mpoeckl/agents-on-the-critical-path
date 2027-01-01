#!/usr/bin/env bash
# Provider namespaces include resources created by Azure Local bootstrap, not only ARM templates.
# Optional AVM resources use empty maintenance, backup, guest configuration, auto-shutdown,
# configuration profile and workspace solution parameters in the repository deployments.
cp_provider_names() {
  local classification="$1" layer="$2"
  case "$classification:$layer" in
    required:platform)
      printf '%s\n' Microsoft.Authorization Microsoft.Resources Microsoft.ManagedIdentity \
        Microsoft.Network Microsoft.Compute Microsoft.Storage Microsoft.KeyVault \
        Microsoft.ContainerRegistry Microsoft.ServiceBus Microsoft.OperationalInsights \
        Microsoft.Insights Microsoft.AlertsManagement Microsoft.Monitor ;;
    required:cloud-zone)
      printf '%s\n' Microsoft.Authorization Microsoft.Resources Microsoft.ManagedIdentity \
        Microsoft.Network Microsoft.Storage Microsoft.KeyVault Microsoft.Sql Microsoft.App \
        Microsoft.Insights Microsoft.OperationalInsights Microsoft.CognitiveServices \
        Microsoft.ApiManagement Microsoft.Web ;;
    required:site)
      printf '%s\n' Microsoft.Authorization Microsoft.Resources Microsoft.ManagedIdentity \
        Microsoft.Network Microsoft.Compute Microsoft.Insights Microsoft.SqlVirtualMachine \
        Microsoft.Kubernetes Microsoft.KubernetesConfiguration Microsoft.ExtendedLocation ;;
    required:tier-b)
      printf '%s\n' Microsoft.Authorization Microsoft.Resources Microsoft.ManagedIdentity \
        Microsoft.Network Microsoft.Compute Microsoft.Storage Microsoft.Insights \
        Microsoft.HybridCompute Microsoft.GuestConfiguration Microsoft.HybridConnectivity \
        Microsoft.AzureStackHCI Microsoft.Kubernetes Microsoft.KubernetesConfiguration \
        Microsoft.ExtendedLocation Microsoft.ResourceConnector Microsoft.HybridContainerService \
        Microsoft.Attestation Microsoft.EdgeMarketplace Microsoft.KubernetesRuntime \
        Microsoft.PolicyInsights Microsoft.AzureArcData ;;
    optional:platform)
      printf '%s\n' Microsoft.Automanage Microsoft.DevTestLab Microsoft.GuestConfiguration \
        Microsoft.Maintenance Microsoft.RecoveryServices Microsoft.SecurityInsights \
        Microsoft.OperationsManagement ;;
    optional:cloud-zone|optional:tier-b) : ;;
    optional:site) printf '%s\n' Microsoft.Maintenance ;;
    required:all|optional:all)
      local item
      for item in platform cloud-zone site tier-b; do
        cp_provider_names "$classification" "$item"
      done | sort -fu ;;
    *) return 1 ;;
  esac
}

cp_optional_provider_message() {
  printf '%s: not registered, used only by an optional module resource that this deployment does not create.\n' "$1"
}
