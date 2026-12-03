#!/usr/bin/env bash
# Shared cp-platform deployment stack settings.
# These values are consumed by command files that source this file.
# shellcheck disable=SC2034
PLATFORM_DENY_SETTINGS_MODE=denyWriteAndDelete
PLATFORM_ACTION_ON_UNMANAGE=deleteAll
PLATFORM_DENY_SETTINGS_EXCLUDED_ACTIONS=(
  Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write
  Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete
  Microsoft.Network/virtualNetworks/peer/action
  Microsoft.Network/virtualNetworks/join/action
  Microsoft.Network/privateDnsZones/join/action
  Microsoft.Network/virtualNetworkGateways/join/action
  Microsoft.Authorization/roleAssignments/write
  Microsoft.Authorization/roleAssignments/delete
  Microsoft.Compute/virtualMachines/start/action
  Microsoft.Compute/virtualMachines/deallocate/action
  Microsoft.Compute/virtualMachines/runCommand/action
  Microsoft.ContainerRegistry/registries/importImage/action
  Microsoft.ContainerRegistry/registries/push/write
  Microsoft.ContainerRegistry/registries/generateCredentials/action
  Microsoft.KeyVault/vaults/secrets/write
  Microsoft.KeyVault/vaults/deploy/action
  Microsoft.KeyVault/vaults/keys/write
  Microsoft.OperationalInsights/workspaces/sharedKeys/action
)
