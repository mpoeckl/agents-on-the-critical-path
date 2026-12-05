#!/usr/bin/env bash
# One-time setup of the Azure test environment for this repository.
# Run it once in Azure Cloud Shell (Bash) as an owner of the test subscription.
#
# What it changes, and nothing else:
# - registers the resource providers that the test deployments use (subscription level);
# - creates one resource group that holds every test resource;
# - creates a user-assigned managed identity for GitHub Actions that only workflows on the
#   main branch of this repository can use (workload identity federation, no secrets);
# - grants that identity Contributor and a constrained right to assign roles on the
#   resource group only, and Reader on the subscription so that quotas can be checked;
# - stores the identifiers as GitHub repository variables and, when given, the supervisor
#   webhook as repository secrets;
# - moves workflow files staged in scripts/setup/workflows into .github/workflows, if any.
#
# Run it from the root of a clone of the repository.
#
# Usage:
#   bash scripts/bootstrap-test-subscription.sh --subscription <id> \
#     [--location swedencentral] [--resource-group rg-critical-path-test] \
#     [--webhook-url <url> --webhook-secret <secret>]

set -euo pipefail

SUBSCRIPTION=""
LOCATION="swedencentral"
RESOURCE_GROUP="rg-critical-path-test"
IDENTITY="id-critical-path-github"
REPO="mpoeckl/agents-on-the-critical-path"
WEBHOOK_URL=""
WEBHOOK_SECRET=""

while [ $# -gt 0 ]; do
  case "$1" in
    --subscription) SUBSCRIPTION="$2"; shift 2 ;;
    --location) LOCATION="$2"; shift 2 ;;
    --resource-group) RESOURCE_GROUP="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --webhook-url) WEBHOOK_URL="$2"; shift 2 ;;
    --webhook-secret) WEBHOOK_SECRET="$2"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done
[ -n "$SUBSCRIPTION" ] || { echo "--subscription is required"; exit 1; }

az account set --subscription "$SUBSCRIPTION"
TENANT=$(az account show --query tenantId -o tsv)

echo "Registering resource providers"
# Microsoft.Web: the outbound virtual network integration of API Management Standard v2 uses a
# subnet delegated to Microsoft.Web/serverFarms and requires the provider to be registered.
# Microsoft.SqlVirtualMachine: SQL Server on an Azure VM of the fidelity site profile.
# Microsoft.KubernetesRuntime: the load balancer extension of AKS on Azure Local (Tier B).
for ns in Microsoft.ManagedIdentity Microsoft.Network Microsoft.Compute Microsoft.Storage \
  Microsoft.KeyVault Microsoft.ContainerRegistry Microsoft.ServiceBus Microsoft.Sql \
  Microsoft.SqlVirtualMachine Microsoft.App \
  Microsoft.OperationalInsights Microsoft.Insights Microsoft.AlertsManagement Microsoft.Monitor \
  Microsoft.CognitiveServices Microsoft.ApiManagement Microsoft.Web Microsoft.Kubernetes \
  Microsoft.KubernetesConfiguration Microsoft.ExtendedLocation Microsoft.HybridCompute \
  Microsoft.HybridConnectivity Microsoft.GuestConfiguration Microsoft.PolicyInsights \
  Microsoft.AzureArcData Microsoft.AzureStackHCI Microsoft.ResourceConnector \
  Microsoft.HybridContainerService Microsoft.Attestation Microsoft.EdgeMarketplace \
  Microsoft.KubernetesRuntime; do
  az provider register --namespace "$ns" --output none
done

echo "Creating the resource group $RESOURCE_GROUP in $LOCATION"
az group create --name "$RESOURCE_GROUP" --location "$LOCATION" \
  --tags project=agents-on-the-critical-path purpose=test --output none
RG_ID=$(az group show --name "$RESOURCE_GROUP" --query id -o tsv)

echo "Creating the managed identity $IDENTITY"
az identity create --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --location "$LOCATION" --output none
CLIENT_ID=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --query clientId -o tsv)
PRINCIPAL_ID=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --query principalId -o tsv)

echo "Trusting workflows on the main branch of $REPO"
# GitHub issues the subject either with names only or, for newer repositories, with the
# immutable owner and repository IDs; trust both forms for the main branch only.
REPO_JSON=$(curl --silent --fail "https://api.github.com/repos/${REPO}")
REPO_ID=$(printf '%s' "$REPO_JSON" | jq -r .id)
OWNER_ID=$(printf '%s' "$REPO_JSON" | jq -r .owner.id)
OWNER_NAME=${REPO%%/*}
REPO_NAME=${REPO#*/}
trust() {
  local name="$1" subject="$2"
  if ! az identity federated-credential show --name "$name" --identity-name "$IDENTITY" \
    --resource-group "$RESOURCE_GROUP" --output none 2>/dev/null; then
    az identity federated-credential create --name "$name" --identity-name "$IDENTITY" \
      --resource-group "$RESOURCE_GROUP" --issuer https://token.actions.githubusercontent.com \
      --subject "$subject" --audiences api://AzureADTokenExchange --output none
  fi
}
trust github-main "repo:${REPO}:ref:refs/heads/main"
trust github-main-ids "repo:${OWNER_NAME}@${OWNER_ID}/${REPO_NAME}@${REPO_ID}:ref:refs/heads/main"

echo "Granting roles"
OWNER_ID=$(az role definition list --name "Owner" --query "[0].name" -o tsv)
UAA_ID=$(az role definition list --name "User Access Administrator" --query "[0].name" -o tsv)
RBAC_ID=$(az role definition list --name "Role Based Access Control Administrator" --query "[0].name" -o tsv)
PRIVILEGED="${OWNER_ID}, ${UAA_ID}, ${RBAC_ID}"
CONDITION="((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAllValues:GuidNotEquals {${PRIVILEGED}})) AND ((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAllValues:GuidNotEquals {${PRIVILEGED}}))"

assign() {
  local role="$1" scope="$2" condition="${3:-}" attempt
  for attempt in 1 2 3 4 5 6; do
    if [ -n "$condition" ]; then
      az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
        --role "$role" --scope "$scope" --condition "$condition" --condition-version "2.0" --output none && return 0
    else
      az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
        --role "$role" --scope "$scope" --output none && return 0
    fi
    echo "Waiting for the identity to replicate (attempt $attempt of 6)"
    sleep 20
  done
  echo "Could not assign the role $role"
  return 1
}
assign "Contributor" "$RG_ID"
assign "Role Based Access Control Administrator" "$RG_ID" "$CONDITION"
assign "Reader" "/subscriptions/$SUBSCRIPTION"

echo "Storing the identifiers in GitHub"
if command -v gh > /dev/null 2>&1; then
  if gh auth status > /dev/null 2>&1; then
    gh auth refresh --hostname github.com --scopes workflow
  else
    gh auth login --hostname github.com --git-protocol https --web --scopes workflow
  fi
  gh variable set AZURE_CLIENT_ID --repo "$REPO" --body "$CLIENT_ID"
  gh variable set AZURE_TENANT_ID --repo "$REPO" --body "$TENANT"
  gh variable set AZURE_SUBSCRIPTION_ID --repo "$REPO" --body "$SUBSCRIPTION"
  gh variable set AZURE_RESOURCE_GROUP --repo "$REPO" --body "$RESOURCE_GROUP"
  gh variable set AZURE_LOCATION --repo "$REPO" --body "$LOCATION"
  if [ -n "$WEBHOOK_URL" ] && [ -n "$WEBHOOK_SECRET" ]; then
    gh secret set SUPERVISOR_WEBHOOK_URL --repo "$REPO" --body "$WEBHOOK_URL"
    gh secret set SUPERVISOR_WEBHOOK_SECRET --repo "$REPO" --body "$WEBHOOK_SECRET"
  fi
  if [ -d scripts/setup/workflows ] && git rev-parse --is-inside-work-tree > /dev/null 2>&1; then
    echo "Installing the GitHub workflows"
    gh auth setup-git
    LOGIN=$(gh api user --jq .login)
    git config user.name "$LOGIN"
    git config user.email "$(gh api user --jq .id)+${LOGIN}@users.noreply.github.com"
    git pull --quiet --ff-only origin main
    mkdir -p .github/workflows
    git mv -f scripts/setup/workflows/*.yml .github/workflows/
    git commit --quiet -m "Install the build workflows"
    git push --quiet origin HEAD:main
  fi
  echo "Done. GitHub repository variables are set."
else
  echo "GitHub CLI not found. Add these repository variables in the repository settings:"
  echo "  AZURE_CLIENT_ID=$CLIENT_ID"
  echo "  AZURE_TENANT_ID=$TENANT"
  echo "  AZURE_SUBSCRIPTION_ID=$SUBSCRIPTION"
  echo "  AZURE_RESOURCE_GROUP=$RESOURCE_GROUP"
  echo "  AZURE_LOCATION=$LOCATION"
fi
