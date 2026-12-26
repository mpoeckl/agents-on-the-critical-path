using './main.bicep'

param run = 'r1a2b3c'
param location = 'swedencentral'
param azureLocalInstanceLocation = 'westeurope'
param vmSize = 'Standard_E32s_v6'
param adminUsername = 'cpadmin'
param adminPassword = 'test-only-not-a-secret'
param azureLocalProviderObjectId = '11111111-2222-4333-8444-555555555555'
param platformVnetId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/providers/Microsoft.Network/virtualNetworks/vnet-cp-platform'
param resolverInboundIp = '10.40.0.4'
param logAnalyticsWorkspaceName = 'logs-test'
param localBoxCommit = '7d50a3e0f50800527909a725b3dcda5d1217178f'
param localBoxSourceUrl = 'https://raw.githubusercontent.com/microsoft/azure_arc/7d50a3e0f50800527909a725b3dcda5d1217178f/azure_jumpstart_localbox/artifacts/PowerShell/Bootstrap.ps1'
param tags = {
  project: 'agents-on-the-critical-path'
}
