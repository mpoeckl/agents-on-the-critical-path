#!/usr/bin/env bash
# Prepare or retire a test subscription. Run from the root of a repository clone in
# Azure Cloud Shell (Bash), or a Linux or WSL shell.
#
# Preparation and removal require subscription Owner, or Contributor together
# with User Access Administrator or Role Based Access Control Administrator,
# without conditions. The deployment identity needs Reader at subscription scope
# or higher and, at the test resource group or an inherited scope, Owner or
# Contributor together with User Access Administrator or Role Based Access
# Control Administrator. A Role Based Access Control Administrator assignment
# must be unconditioned or use the exact restrictive condition created below.
# Setup and removal keep the preparation requirement; check validates deployment
# access. The optional subscription purge role is required only by commands
# that purge soft-deleted resources.
# Other prerequisites: az, bicep, python3, openssl, timeout and jq. Tier B setup
# requires directory read access to its service principals. Federation setup
# (--github-federation) also needs curl and the GitHub CLI signed in with
# repository administration rights, or use --skip-github.
#
# Setup registers the deployment providers, creates the resource group with project,
# purpose tags and adds Azure Local and Kubernetes runtime service principal object ID
# tags when they can be read. Missing Tier B tags do not block Tier A setup. It
# optionally creates a user-assigned managed identity. When `--github-federation`
# is supplied, it trusts two GitHub Actions federated credentials for main only:
# one subject uses names, the other immutable owner and repository IDs, because
# GitHub can issue either form. It assigns
# Contributor and Role Based Access Control Administrator on the group, with a
# condition preventing assignment or removal of Owner, User Access Administrator
# and Role Based Access Control Administrator, and Reader on the subscription.
# It sets five repository variables. --skip-github prints the variables.
# --no-federation only registers providers and prepares the tagged resource group.
# It creates no deployment identity, federated credential or repository setting.
# A second setup run changes nothing when the existing setup is correct.
#
# --check changes nothing and reports the setup and capabilities. --remove previews
# removal; --remove --yes removes the identity's role assignments and resource
# group after deployments and protected backup items have been removed. --force also
# permits other resources in that group to be deleted, but never bypasses deployment
# stack or protected backup item checks. Removal never changes GitHub and lists
# soft-deleted resources and available purge commands without purging them.
# Every mode reports capabilities; compiled regional resource checks run in --check.
# The table never requests quota.
#
#   bash scripts/bootstrap-test-subscription.sh --subscription <id> --github-federation --repo <owner/repo>
#   bash scripts/bootstrap-test-subscription.sh --subscription <id> --no-federation
#   bash scripts/bootstrap-test-subscription.sh --subscription <id> --check
#   bash scripts/bootstrap-test-subscription.sh --subscription <id> --remove --yes
#
# Exit 0 on success (setup may report capability gaps, and removal may be a
# preview); exit 1 on an error, a refused removal, or gaps in --check. Check
# mode exits 2 when it cannot run to completion.
if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  echo "Bash 4 or newer is required. Run this script in Azure Cloud Shell, Linux or WSL." >&2
  exit 1
fi
set -euo pipefail

SUBSCRIPTION=""
LOCATION="swedencentral"
RESOURCE_GROUP="rg-critical-path-test"
IDENTITY="id-critical-path-github"
IDENTITY_EXPLICIT=0
REPO=""
MODE=setup
YES=0
FORCE=0
SKIP_GITHUB=0
NO_FEDERATION=1
FEDERATION_REQUESTED=0
NO_FEDERATION_REQUESTED=0
CONFIRM_SUBJECTS=0
SUBSCRIPTION_PURGE_ROLE=0
PURGE_ROLE_NAME="Critical Path Soft-Deleted Resource Purger"
DEPLOYMENT_PRINCIPAL=""
AZURE_LOCAL_APP_ID="1412d89f-b8a8-4111-b4fd-e82905cbd85d"
KUBERNETES_RUNTIME_APP_ID="087fca6e-4606-4d41-b3f6-5ebdf75b8b4c"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

usage() {
  echo "Usage: $0 --subscription <id> [--location <region>] [--resource-group <name>] [--identity-name <name>] [--github-federation --repo <owner/repo> [--confirm-subjects] [--skip-github] [--subscription-purge-role]] [--no-federation] [--check | --remove [--yes] [--force]]"
  echo "Default: set up the subscription. --check: inspect without changes. --remove: preview removal; add --yes to remove."
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --subscription|--location|--resource-group|--identity-name|--repo)
      if [ "$#" -lt 2 ] || [ -z "$2" ] || [[ "$2" == --* ]]; then usage >&2; exit 1; fi
      case "$1" in
        --subscription) SUBSCRIPTION="$2" ;;
        --location) LOCATION="$2" ;;
        --resource-group) RESOURCE_GROUP="$2" ;;
        --identity-name) IDENTITY="$2"; IDENTITY_EXPLICIT=1 ;;
        --repo) REPO="$2" ;;
      esac
      shift 2 ;;
    --check|--remove)
      [ "$MODE" = setup ] || { usage >&2; exit 1; }
      MODE="${1#--}"; shift ;;
    --yes) YES=1; shift ;;
    --force) FORCE=1; shift ;;
    --skip-github) SKIP_GITHUB=1; shift ;;
    --github-federation) FEDERATION_REQUESTED=1; NO_FEDERATION=0; shift ;;
    --no-federation) NO_FEDERATION_REQUESTED=1; NO_FEDERATION=1; shift ;;
    --confirm-subjects) CONFIRM_SUBJECTS=1; shift ;;
    --subscription-purge-role) SUBSCRIPTION_PURGE_ROLE=1; shift ;;
    --help|-h) usage; exit 0 ;;
    *) usage >&2; exit 1 ;;
  esac
done
[ -n "$SUBSCRIPTION" ] || { echo "--subscription is required" >&2; exit 1; }
if [ "$SUBSCRIPTION_PURGE_ROLE" -eq 1 ] &&
  { [ "$NO_FEDERATION" -eq 1 ] || [ "$MODE" = remove ]; }; then
  echo "--subscription-purge-role requires setup or --check with --github-federation." >&2
  exit 1
fi
[[ "$IDENTITY" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{2,127}$ ]] || {
  echo "Invalid managed identity name." >&2; exit 1
}
if [ "$FEDERATION_REQUESTED" -eq 1 ] && [ "$NO_FEDERATION_REQUESTED" -eq 1 ]; then
  echo "--github-federation and --no-federation cannot be combined." >&2; exit 1
fi
if [ "$FEDERATION_REQUESTED" -eq 1 ]; then
  [ "$MODE" != remove ] || { echo "--github-federation cannot be used with --remove." >&2; exit 1; }
  [ -n "$REPO" ] || { echo "--repo is required with --github-federation." >&2; exit 1; }
  [[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "Invalid repository." >&2; exit 1; }
elif [ "$CONFIRM_SUBJECTS" -eq 1 ] || [ "$SKIP_GITHUB" -eq 1 ]; then
  echo "GitHub options require --github-federation." >&2; exit 1
fi
[ "$CONFIRM_SUBJECTS" -eq 0 ] || [ "$MODE" = setup ] || { echo "--confirm-subjects requires setup." >&2; exit 1; }
if [ "$MODE" != remove ] && { [ "$YES" -eq 1 ] || [ "$FORCE" -eq 1 ]; }; then
  echo "--yes and --force require --remove." >&2; exit 1
fi
if [ "$MODE" = check ]; then
  set -E
  trap 'exit 2' ERR
fi
tools=(az jq bicep python3 openssl timeout)
[ "$NO_FEDERATION" -eq 1 ] || tools+=(curl)
for tool in "${tools[@]}"; do
  command -v "$tool" >/dev/null 2>&1 || { echo "$tool is required." >&2; [ "$MODE" = check ] && exit 2 || exit 1; }
done
az_version=$(az version --output json --only-show-errors) || {
  echo "Could not read the Azure CLI version." >&2; [ "$MODE" = check ] && exit 2 || exit 1
}
jq -e '."azure-cli" | strings | test("^[0-9]+\\.[0-9]+\\.[0-9]+")' <<<"$az_version" >/dev/null || {
  echo "Could not read the Azure CLI version." >&2; [ "$MODE" = check ] && exit 2 || exit 1
}
az stack group --help >/dev/null 2>&1 || {
  echo "The Azure CLI does not provide deployment stack commands." >&2
  [ "$MODE" = check ] && exit 2 || exit 1
}

# Passing the subscription explicitly avoids changing the user's CLI configuration.
account=$(az account show --subscription "$SUBSCRIPTION" -o json)
SUBSCRIPTION=$(jq -er '.id | select(type == "string" and length > 0)' <<<"$account")
TENANT=$(jq -er '.tenantId | select(type == "string" and length > 0)' <<<"$account")
selected_tenant=$(az account show --query tenantId -o tsv) || {
  echo "Could not read the selected Azure CLI tenant." >&2; [ "$MODE" = check ] && exit 2 || exit 1
}
if [ "${selected_tenant,,}" != "${TENANT,,}" ]; then
  echo "The selected Azure CLI tenant differs from the subscription tenant. Select a subscription in tenant $TENANT before running this script." >&2
  [ "$MODE" = check ] && exit 2 || exit 1
fi
RG_ID="/subscriptions/$SUBSCRIPTION/resourceGroups/$RESOURCE_GROUP"
SUB_ID="/subscriptions/$SUBSCRIPTION"
ISSUER="https://token.actions.githubusercontent.com"
AUDIENCE="api://AzureADTokenExchange"
OWNER_NAME=${REPO%%/*}
REPO_NAME=${REPO#*/}

# Keep this literal loop as the source for scripts/azure-ops.d/providers.sh.
# Microsoft.Web supports outbound virtual network integration of API Management.
# Microsoft.SqlVirtualMachine supports the fidelity site profile.
# Microsoft.KubernetesRuntime supports the AKS on Azure Local load balancer extension.
providers=()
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
  providers+=("$ns")
done

report() {
  printf '| %s | %s |\n' "$1" "$2"
  [ "$2" = OK ] || [ "$2" = "present, not verified" ] || GAPS=1
}

preflight() {
  local principal type app_id assignments
  if [ "$NO_FEDERATION" -eq 1 ] && [ -n "${CP_DEPLOYER_OBJECT_ID:-}" ]; then
    principal="$CP_DEPLOYER_OBJECT_ID"
  else
    type=$(jq -r '.user.type // ""' <<<"$account")
    case "$type" in
      user) principal=$(az ad signed-in-user show --query id -o tsv) || principal="" ;;
      servicePrincipal)
        app_id=$(jq -r '.user.name // ""' <<<"$account")
        principal=$(az ad sp show --id "$app_id" --query id -o tsv) || principal="" ;;
      *) principal="" ;;
    esac
  fi
  if [[ ! "$principal" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
    echo "Could not read the signed-in principal object ID." >&2; return 1
  fi
  assignments=$(az role assignment list --assignee "$principal" --include-groups \
    --include-inherited --scope "$SUB_ID" --subscription "$SUBSCRIPTION" -o json) || {
    echo "Could not read subscription role assignments for the signed-in principal." >&2; return 1
  }
  if ! jq -e 'type == "array"' <<<"$assignments" >/dev/null 2>&1; then
    echo "Could not read subscription role assignments for the signed-in principal." >&2; return 1
  fi
  if ! jq -e --arg scope "${SUB_ID,,}" '
    [.[] | select((.condition // "") == "")
      | select(((.scope // "") | ascii_downcase) as $s |
          $s == $scope or $s == "/" or ($s | startswith("/providers/microsoft.management/managementgroups/")))
      | .roleDefinitionName] as $roles
    | ($roles | index("Owner")) != null or
      (($roles | index("Contributor")) != null and
       (($roles | index("User Access Administrator")) != null or
        ($roles | index("Role Based Access Control Administrator")) != null))
  ' <<<"$assignments" >/dev/null; then
    echo "Subscription Owner, or Contributor and User Access Administrator or Role Based Access Control Administrator, is required without conditions." >&2
    return 1
  fi
}

get_repo_subjects() {
  local repo_json repo_id owner_id configured_repo=""
  if [ -n "${GITHUB_REPOSITORY:-}" ] && [ "${GITHUB_REPOSITORY,,}" != "${REPO,,}" ]; then
    echo "The explicit repository differs from GITHUB_REPOSITORY; refusing federation." >&2; return 1
  fi
  if github_available; then
    configured_repo=$(gh repo view --json nameWithOwner --jq .nameWithOwner 2>/dev/null) || configured_repo=""
    if [ -n "$configured_repo" ] && [ "${configured_repo,,}" != "${REPO,,}" ]; then
      echo "The explicit repository differs from the configured GitHub repository; refusing federation." >&2; return 1
    fi
    repo_json=$(gh api "repos/$REPO") || repo_json=""
  else
    repo_json=$(curl --silent --show-error --fail "https://api.github.com/repos/${REPO}") || repo_json=""
  fi
  if ! repo_id=$(jq -er '.id | select(type == "number" and . > 0)' <<<"$repo_json" 2>/dev/null) ||
     ! owner_id=$(jq -er '.owner.id | select(type == "number" and . > 0)' <<<"$repo_json" 2>/dev/null); then
    echo "Could not read repository IDs for $REPO. Sign in to the GitHub CLI and retry." >&2; return 1
  fi
  SUBJECT_MAIN="repo:${REPO}:ref:refs/heads/main"
  SUBJECT_IDS="repo:${OWNER_NAME}@${owner_id}/${REPO_NAME}@${repo_id}:ref:refs/heads/main"
}

role_condition() {
  local owner_id uaa_id rbac_id privileged
  owner_id=$(az role definition list --name "Owner" --subscription "$SUBSCRIPTION" --query '[0].name' -o tsv)
  uaa_id=$(az role definition list --name "User Access Administrator" --subscription "$SUBSCRIPTION" --query '[0].name' -o tsv)
  rbac_id=$(az role definition list --name "Role Based Access Control Administrator" --subscription "$SUBSCRIPTION" --query '[0].name' -o tsv)
  [[ "$owner_id" =~ ^[0-9a-fA-F-]{36}$ && "$uaa_id" =~ ^[0-9a-fA-F-]{36}$ && "$rbac_id" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  privileged="${owner_id}, ${uaa_id}, ${rbac_id}"
  CONDITION="((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAllValues:GuidNotEquals {${privileged}})) AND ((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAllValues:GuidNotEquals {${privileged}}))"
}

object_id() {
  local app_id="$1" id error_file error attempt
  error_file=$(mktemp) || return 4
  for attempt in 1 2 3; do
    if id=$(az ad sp list --filter "appId eq '$app_id'" --query '[0].id' -o tsv \
      --only-show-errors 2>"$error_file"); then
      rm -f "$error_file"
      if [[ "$id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
        printf '%s\n' "$id"
        return 0
      fi
      return 1
    fi
    error=$(<"$error_file")
    if grep -Eiq 'ServicePrincipalNotFound|ResourceNotFound|NotFound|not found|could not be found' <<<"$error"; then
      rm -f "$error_file"
      return 1
    fi
    if grep -Eiq 'Authorization_RequestDenied|AuthorizationFailed|Forbidden|Insufficient privileges|does not have permission|access denied' <<<"$error"; then
      rm -f "$error_file"
      return 2
    fi
    if grep -Eiq 'TooManyRequests|Throttl(ed|ing)|InternalServerError|ServiceUnavailable|BadGateway|GatewayTimeout|\((429|5[0-9]{2})\)|(^|[^[:alnum:]_])(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+(429|5[0-9]{2})([^0-9]|$)|connection reset|connection aborted|ConnectionResetError|remote end closed connection' <<<"$error"; then
      if [ "$attempt" -lt 3 ]; then
        printf 'Retrying service principal lookup after transient Azure error (attempt %s/3).\n' "$attempt" >&2
        sleep "${BOOTSTRAP_PRINCIPAL_RETRY_SECONDS:-$attempt}"
        continue
      fi
      rm -f "$error_file"
      return 3
    fi
    rm -f "$error_file"
    return 4
  done
  rm -f "$error_file"
  return 4
}

tier_b_missing_tag_notice() {
  local name="$1" principal_name="$2" status="$3"
  case "$status" in
    1) printf 'Tier B tag %s is missing: the %s service principal was not found; provider registration may still be in progress. Run ./deploy.sh prepare again with an account that can read service principals before any Tier B command.\n' "$name" "$principal_name" ;;
    2) printf 'Tier B tag %s is missing: directory read access to the %s service principal was denied. Run ./deploy.sh prepare again with an account that can read service principals before any Tier B command.\n' "$name" "$principal_name" ;;
    3) printf 'Tier B tag %s is missing: the %s service principal lookup still failed after transient Azure errors. Run ./deploy.sh prepare again with an account that can read service principals before any Tier B command.\n' "$name" "$principal_name" ;;
    0) printf 'Tier B tag %s is missing: the %s service principal was read but the tag has not been set. Run ./deploy.sh prepare again with an account that can read service principals before any Tier B command.\n' "$name" "$principal_name" ;;
    *) printf 'Tier B tag %s is missing: the %s service principal lookup failed with a non-transient Azure CLI error. Run ./deploy.sh prepare again with an account that can read service principals before any Tier B command.\n' "$name" "$principal_name" ;;
  esac
}

identity_from_group() {
  local group="$1" stored
  stored="$(jq -er '.tags.cpPipelineIdentityName // "" | strings' <<<"$group")" || return 1
  [ -n "$stored" ] || return 0
  [[ "$stored" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{2,127}$ ]] || {
    echo "The pipeline identity tag is invalid." >&2; return 1
  }
  if [ "$IDENTITY_EXPLICIT" -eq 1 ] && [ "${IDENTITY,,}" != "${stored,,}" ]; then
    echo "The specified identity differs from the resource group identity tag." >&2
    return 1
  fi
  IDENTITY="$stored"
}

credential_correct() {
  local credential="$1" subject="$2"
  jq -e --arg issuer "$ISSUER" --arg subject "$subject" --arg audience "$AUDIENCE" '
    .issuer == $issuer and .subject == $subject and .audiences == [$audience]
    and (.claimsMatchingExpression // null) == null
  ' <<<"$credential" >/dev/null
}
credentials_trusted() {
  jq -e --arg issuer "$ISSUER" --arg main "$SUBJECT_MAIN" --arg ids "$SUBJECT_IDS" --arg audience "$AUDIENCE" '
    type == "array" and all(.[];
      ((.name == "github-main" and .subject == $main) or
       (.name == "github-main-ids" and .subject == $ids)) and
      .issuer == $issuer and .audiences == [$audience] and
      (.claimsMatchingExpression // null) == null)
  ' <<<"$1" >/dev/null
}
role_correct() {
  local roles="$1" role="$2" scope="$3" condition="${4:-}"
  jq -e --arg role "$role" --arg scope "${scope,,}" --arg condition "$condition" '
    [.[] | select(.roleDefinitionName == $role and ((.scope // "" | ascii_downcase) == $scope))] as $matches
    | ($matches | length) == 1 and
      ($matches[0] | ((.condition // "") == $condition)
      and (if $condition == "" then true else .conditionVersion == "2.0" end))
  ' <<<"$roles" >/dev/null
}
effective_role_correct() {
  local roles="$1" role="$2" condition="${3:-}" condition_version="${4:-}" subscription_only="${5:-false}"
  jq -e --arg role "$role" --arg rg "${RG_ID,,}" --arg sub "${SUB_ID,,}" \
    --arg condition "$condition" --arg version "$condition_version" \
    --argjson subscriptionOnly "$subscription_only" '
    any(.[]; .roleDefinitionName == $role
      and ((.condition // "") == $condition)
      and (if $condition == "" then true else .conditionVersion == $version end)
      and (((.scope // "") | ascii_downcase) as $scope
        | if $subscriptionOnly then
            $scope != $rg and ($scope == $sub or $scope == "/" or
              ($scope | startswith("/providers/microsoft.management/managementgroups/")))
          else
            $scope == $rg or $scope == $sub or $scope == "/" or
              ($scope | startswith("/providers/microsoft.management/managementgroups/"))
          end))
  ' <<<"$roles" >/dev/null
}
custom_subscription_read_role() {
  local roles="$1" candidates role scope definition
  candidates=$(jq -r --arg rg "${RG_ID,,}" --arg sub "${SUB_ID,,}" '
    .[] | select((.condition // "") == "")
    | (.scope // "" | ascii_downcase) as $scope
    | select($scope != $rg and ($scope == $sub or $scope == "/" or
        ($scope | startswith("/providers/microsoft.management/managementgroups/"))))
    | [.roleDefinitionName, .scope] | @tsv
  ' <<<"$roles") || return 2
  while IFS=$'\t' read -r role scope; do
    [ -n "$role" ] || continue
    case "$role" in
      Reader|Contributor|Owner|"User Access Administrator"|"Role Based Access Control Administrator")
        continue ;;
    esac
    if ! definition=$(az role definition list --name "$role" --scope "$scope" \
      --subscription "$SUBSCRIPTION" -o json); then
      echo "Could not read the definition of assigned subscription role $role." >&2
      return 2
    fi
    if ! jq -e 'type == "array" and all(.[]; type == "object")' \
      <<<"$definition" >/dev/null 2>&1; then
      echo "The definition of assigned subscription role $role is malformed." >&2
      return 2
    fi
    if jq -e --arg role "$role" '
      [.[] | select((.roleName // .Name) == $role)] as $matches
      | ($matches | length) == 1
        and any($matches[0].permissions[]?;
          any(.actions[]?; . == "*" or . == "*/read")
          and ((.notActions // []) | length == 0))
    ' <<<"$definition" >/dev/null 2>&1; then
      return 0
    fi
  done <<<"$candidates"
  return 1
}
deployment_preflight() {
  local principal type app_id assignments owner contributor uaa rbac reader purge
  local definition_status
  local -a assignment_args
  type=$(jq -r '.user.type // ""' <<<"$account")
  if [ -n "${CP_DEPLOYER_OBJECT_ID:-}" ]; then
    principal="$CP_DEPLOYER_OBJECT_ID"
  else
    case "$type" in
      user) principal=$(az ad signed-in-user show --query id -o tsv) || principal="" ;;
      servicePrincipal)
        app_id=$(jq -r '.user.name // ""' <<<"$account")
        principal=$(az ad sp show --id "$app_id" --query id -o tsv) || principal="" ;;
      *) principal="" ;;
    esac
  fi
  if [[ ! "$principal" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
    echo "Could not read the signed-in deployment principal object ID." >&2
    return 2
  fi
  DEPLOYMENT_PRINCIPAL="${principal,,}"
  if ! role_condition; then
    echo "Could not read the role definitions needed to check deployment access." >&2
    return 2
  fi
  assignment_args=(role assignment list --assignee-object-id "$principal" \
    --fill-principal-name false --include-inherited --scope "$RG_ID" \
    --subscription "$SUBSCRIPTION" -o json)
  if [ "$type" = user ]; then assignment_args+=(--include-groups); fi
  assignments=$(az "${assignment_args[@]}") || {
    echo "Could not read role assignments for the signed-in deployment principal." >&2
    return 2
  }
  if ! jq -e 'type == "array" and all(.[]; type == "object" and
    (.roleDefinitionName | type == "string") and (.scope | type == "string") and
    ((.condition == null) or (.condition | type == "string")) and
    ((.conditionVersion == null) or (.conditionVersion | type == "string")))' \
    <<<"$assignments" >/dev/null 2>&1; then
    echo "Could not read role assignments for the signed-in deployment principal." >&2
    return 2
  fi
  owner=0; contributor=0; uaa=0; rbac=0; reader=0; purge=0
  effective_role_correct "$assignments" "Owner" && owner=1
  effective_role_correct "$assignments" "Contributor" && contributor=1
  effective_role_correct "$assignments" "User Access Administrator" && uaa=1
  if effective_role_correct "$assignments" "Role Based Access Control Administrator" ||
    effective_role_correct "$assignments" "Role Based Access Control Administrator" \
      "$CONDITION" "2.0"; then
    rbac=1
  fi
  for app_id in Reader Contributor Owner "User Access Administrator"; do
    if effective_role_correct "$assignments" "$app_id" "" "" true; then reader=1; break; fi
  done
  if [ "$reader" -eq 0 ]; then
    if effective_role_correct "$assignments" "Role Based Access Control Administrator" "" "" true ||
      effective_role_correct "$assignments" "Role Based Access Control Administrator" \
        "$CONDITION" "2.0" true; then
      reader=1
    else
      if custom_subscription_read_role "$assignments"; then
        reader=1
      else
        definition_status=$?
        [ "$definition_status" -eq 1 ] || return 2
      fi
    fi
  fi
  effective_role_correct "$assignments" "$PURGE_ROLE_NAME" "" "" true && purge=1

  if [ "$owner" -eq 1 ]; then
    report "Deployment role Owner at $RESOURCE_GROUP or inherited" OK
  else
    if [ "$contributor" -eq 1 ]; then
      report "Deployment role Contributor at $RESOURCE_GROUP or inherited" OK
    else
      report "Deployment role Contributor at $RESOURCE_GROUP or inherited" missing
    fi
    if [ "$uaa" -eq 1 ]; then
      report "Deployment role User Access Administrator at $RESOURCE_GROUP or inherited" OK
    elif [ "$rbac" -eq 1 ]; then
      report "Deployment role Role Based Access Control Administrator (unconditioned or with setup condition) at $RESOURCE_GROUP or inherited" OK
    else
      report "Deployment role User Access Administrator or Role Based Access Control Administrator (unconditioned or with setup condition) at $RESOURCE_GROUP or inherited" missing
    fi
    if [ "$contributor" -ne 1 ] || { [ "$uaa" -ne 1 ] && [ "$rbac" -ne 1 ]; }; then
      GAPS=1
    fi
  fi
  if [ "$reader" -eq 1 ]; then
    report "Subscription read access (Reader or broader) at subscription or inherited" OK
  else
    report "Subscription read access (Reader or broader) at subscription or inherited" missing
  fi
  if [ "$purge" -eq 1 ]; then
    printf '| Optional subscription purge role | present |\n'
  else
    printf '| Optional subscription purge role | not assigned (only required for purge) |\n'
  fi
}
purge_role_definition() {
  jq -cn --arg name "$PURGE_ROLE_NAME" --arg scope "$SUB_ID" '{
    Name:$name,
    IsCustom:true,
    Description:"Purges soft-deleted platform resources during final test environment cleanup.",
    Actions:[
      "Microsoft.KeyVault/locations/deletedVaults/purge/action",
      "Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete",
      "Microsoft.ApiManagement/locations/deletedservices/delete"
    ],
    NotActions:[],
    AssignableScopes:[$scope]
  }'
}

purge_role_definition_correct() {
  jq -e --arg name "$PURGE_ROLE_NAME" --arg scope "$SUB_ID" '
    [.[] | select((.roleName // .Name) == $name)] as $matches
    | ($matches | length) == 1 and
      ($matches[0] | .isCustom == true or .IsCustom == true or .roleType == "CustomRole") and
      ($matches[0] | ((.assignableScopes // .AssignableScopes) == [$scope])) and
      ($matches[0] | (
        (.permissions[0].actions // .Actions // []) | sort
      ) == [
        "Microsoft.ApiManagement/locations/deletedservices/delete",
        "Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete",
        "Microsoft.KeyVault/locations/deletedVaults/purge/action"
      ])
  ' <<<"$1" >/dev/null
}

ensure_subscription_purge_role() {
  local principal="$1" definition existing roles existing_count
  definition="$(purge_role_definition)" || return 1
  existing="$(az role definition list --name "$PURGE_ROLE_NAME" --scope "$SUB_ID" \
    --subscription "$SUBSCRIPTION" -o json)" || {
    echo "Could not read the subscription purge role definition." >&2; return 1
  }
  jq -e 'type == "array"' <<<"$existing" >/dev/null || {
    echo "The subscription purge role inventory is malformed." >&2; return 1
  }
  if jq -e --arg name "$PURGE_ROLE_NAME" \
    'any(.[]; (.roleName // .Name) == $name)' <<<"$existing" >/dev/null; then
    purge_role_definition_correct "$existing" || {
      echo "The subscription purge role exists with different permissions; correct it before retrying." >&2
      return 1
    }
  else
    az role definition create --role-definition "$definition" \
      --subscription "$SUBSCRIPTION" --output none || return 1
  fi
  roles="$(az role assignment list --assignee-object-id "$principal" --all \
    --subscription "$SUBSCRIPTION" -o json)" || return 1
  jq -e 'type == "array"' <<<"$roles" >/dev/null || return 1
  if role_correct "$roles" "$PURGE_ROLE_NAME" "$SUB_ID"; then return 0; fi
  existing_count="$(jq -er --arg name "$PURGE_ROLE_NAME" --arg scope "${SUB_ID,,}" '
    [.[] | select(.roleDefinitionName == $name and ((.scope // "" | ascii_downcase) == $scope))]
    | length
  ' <<<"$roles")" || return 1
  [ "$existing_count" -eq 0 ] || {
    echo "The subscription purge role assignment exists in an unexpected form." >&2
    return 1
  }
  az role assignment create --assignee-object-id "$principal" \
    --assignee-principal-type ServicePrincipal --role "$PURGE_ROLE_NAME" \
    --scope "$SUB_ID" --subscription "$SUBSCRIPTION" --output none
}

parameter() {
  local file="$1" name="$2" value
  value=$(sed -nE "s/^[[:space:]]*param[[:space:]]+${name}[[:space:]]*=[[:space:]]*'([^']*)'[[:space:]]*$/\\1/p; s/^[[:space:]]*param[[:space:]]+${name}[[:space:]]*=[[:space:]]*([0-9]+)[[:space:]]*$/\\1/p" "$ROOT/$file")
  if [ -z "$value" ] || [[ "$value" == *$'\n'* ]]; then echo "Cannot read parameter $name from $file." >&2; return 1; fi
  printf '%s\n' "$value"
}

capability() {
  printf '| %s | %s | %s | %s |\n' "$1" "$2" "$3" "$4"
  [ "$4" = OK ] || GAPS=1
}

regional_template_resource_types() {
  python3 - "$ROOT/infra/platform/main.bicep" "$ROOT/infra/cloud-zone/main.bicep" <<'PY'
import json
import re
import subprocess
import sys

types = set()

def resolve(value, parameters):
    if isinstance(value, str):
        match = re.fullmatch(r"\[parameters\('([^']+)'\)\]", value, re.I)
        if match:
            return parameters.get(match.group(1).lower(), value)
    return value

for path in sys.argv[1:]:
    result = subprocess.run(
        ["bicep", "build", "--stdout", path],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode:
        print(path)
        raise SystemExit(1)
    template = json.loads(result.stdout)

    def visit(value, parameters):
        if isinstance(value, dict):
            resource_type = value.get("type")
            if (
                isinstance(resource_type, str)
                and isinstance(value.get("apiVersion"), str)
                and "location" in value
                and str(resolve(value["location"], parameters)).lower() != "global"
                and resource_type.startswith("Microsoft.")
                and resource_type.lower() != "microsoft.resources/deployments"
            ):
                types.add(resource_type)
            properties = value.get("properties", {})
            if (isinstance(resource_type, str)
                    and resource_type.lower() == "microsoft.resources/deployments"
                    and isinstance(properties, dict)
                    and isinstance(properties.get("template"), dict)):
                nested = properties["template"]
                nested_parameters = {
                    key.lower(): resolve(item.get("defaultValue"), parameters)
                    for key, item in nested.get("parameters", {}).items()
                    if isinstance(item, dict)
                }
                nested_parameters.update({
                    key.lower(): resolve(item["value"], parameters)
                    for key, item in properties.get("parameters", {}).items()
                    if isinstance(item, dict) and "value" in item
                })
                visit(nested, nested_parameters)
                return
            for child in value.values():
                visit(child, parameters)
        elif isinstance(value, list):
            for child in value:
                visit(child, parameters)

    visit(template, {})

if not types:
    raise SystemExit(1)
for resource_type in sorted(types, key=str.lower):
    print(f"{resource_type.split('/', 1)[0]}|{resource_type.split('/', 1)[1]}")
PY
}

capabilities() {
  local build node host local_location model version sku capacity skus usage data size count row family cores restricted zones
  local models model_usage local_provider total=0 families='{}' current need limit free complete=1 advice=""
  local provider resource_type regional resources registration matched available label
  printf '\n| Capability | Needed | Available | Result |\n| --- | --- | --- | --- |\n'
  if ! build=$(parameter infra/platform/test.bicepparam buildMachineSize) ||
     ! node=$(parameter infra/sites/cloud/test.bicepparam nodeSize) ||
     ! host=$(parameter infra/tier-b/test.bicepparam vmSize) ||
     ! local_location=$(parameter infra/tier-b/test.bicepparam azureLocalInstanceLocation) ||
     ! model=$(parameter infra/cloud-zone/test.bicepparam openAiModelName) ||
     ! version=$(parameter infra/cloud-zone/test.bicepparam openAiModelVersion) ||
     ! sku=$(parameter infra/cloud-zone/test.bicepparam openAiDeploymentSku) ||
     ! capacity=$(parameter infra/cloud-zone/test.bicepparam openAiCapacity); then
    capability "Deployment parameters" configured readable unavailable; return
  fi
  for data in "$build:1" "$node:2" "$host:1"; do
    size=${data%:*}; count=${data##*:}
    skus=$(az vm list-skus --location "$LOCATION" --size "$size" --all --resource-type virtualMachines --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || skus='[]'
    row=$(jq -r --arg size "$size" '
      [.[] | select((.name | ascii_downcase) == ($size | ascii_downcase))
       | [(.family // ""), ([.capabilities[]? | select(.name == "vCPUs") | .value][0] // ""),
          ([.restrictions[]? | select((.type // "" | ascii_downcase) == "location") | .reasonCode // "unknown"] | join(", ")),
          ([.restrictions[]? | select((.type // "" | ascii_downcase) == "zone") |
            (.restrictionInfo.zones // .values // [])[]] | unique | join(", "))] | @json][0] // empty
    ' <<<"$skus" 2>/dev/null) || row=""
    family=$(jq -r '.[0] // ""' <<<"${row:-null}")
    cores=$(jq -r '.[1] // ""' <<<"${row:-null}")
    restricted=$(jq -r '.[2] // ""' <<<"${row:-null}")
    zones=$(jq -r '.[3] // ""' <<<"${row:-null}")
    if [ -z "$family" ] || [[ ! "$cores" =~ ^[0-9]+$ ]] || [ "$cores" -eq 0 ]; then
      capability "VM $size in $LOCATION" "$count instances" "${restricted:-unknown}" unavailable
      complete=0
      continue
    fi
    if [ -n "$restricted" ]; then
      capability "VM $size in $LOCATION ($family)" "$count instances" "$cores vCPUs each; location restriction: $restricted" restricted
    elif [ -n "$zones" ]; then
      capability "VM $size in $LOCATION ($family)" "$count instances" "$cores vCPUs each; excluded zones: $zones" OK
    else capability "VM $size in $LOCATION ($family)" "$count instances" "$cores vCPUs each" OK; fi
    need=$((cores * count)); total=$((total + need))
    families=$(jq -cn --argjson f "$families" --arg family "${family,,}" --argjson n "$need" '$f + {($family): (($f[$family] // 0) + $n)}')
  done
  # Usage values can be decimals, such as 170.0 for Azure OpenAI; they are compared as whole numbers.
  usage=$(az vm list-usage --location "$LOCATION" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || usage='[]'
  while IFS=$'\t' read -r family need; do
    [ -n "$family" ] || continue
    row=$(jq -r --arg family "$family" '[.[] | select((.name.value | ascii_downcase) == $family) | [(.currentValue | tonumber | floor), (.limit | tonumber | floor)] | @tsv][0] // empty' <<<"$usage" 2>/dev/null) || row=""
    IFS=$'\t' read -r current limit <<<"$row"
    if [[ "$current" =~ ^[0-9]+$ && "$limit" =~ ^[0-9]+$ ]] && [ $((limit - current)) -ge "$need" ]; then
      capability "Quota $family" "$need vCPUs" "$((limit - current)) vCPUs" OK
    elif [[ "$current" =~ ^[0-9]+$ && "$limit" =~ ^[0-9]+$ ]]; then
      free=$((limit - current)); capability "Quota $family" "$need vCPUs" "$free vCPUs" insufficient
      advice+="Request at least $((need - free)) additional $family vCPUs in $LOCATION."$'\n'
    else
      capability "Quota $family" "$need vCPUs" unknown unavailable
      advice+="Verify or request at least $need free $family vCPUs in $LOCATION."$'\n'
    fi
  done < <(jq -r 'to_entries[] | [.key, .value] | @tsv' <<<"$families")
  row=$(jq -r '[.[] | select((.name.value | ascii_downcase) == "cores") | [(.currentValue | tonumber | floor), (.limit | tonumber | floor)] | @tsv][0] // empty' <<<"$usage" 2>/dev/null) || row=""
  IFS=$'\t' read -r current limit <<<"$row"
  if [[ "$current" =~ ^[0-9]+$ && "$limit" =~ ^[0-9]+$ ]]; then
    free=$((limit - current))
    if [ "$complete" -eq 1 ] && [ "$free" -ge "$total" ]; then
      capability "Quota total vCPUs" "$total vCPUs" "$free vCPUs" OK
    else
      capability "Quota total vCPUs" "$total known vCPUs" "$free vCPUs" insufficient-or-unknown
      if [ "$free" -lt "$total" ]; then advice+="Request at least $((total - free)) additional total vCPUs in $LOCATION."$'\n'; fi
    fi
  else
    capability "Quota total vCPUs" "$total known vCPUs" unknown unavailable
    advice+="Verify or request at least $total known free total vCPUs in $LOCATION."$'\n'
  fi
  models=$(az cognitiveservices model list --location "$LOCATION" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || models='[]'
  if jq -e --arg name "$model" --arg version "$version" --arg sku "$sku" '
    any(.[]; .kind == "OpenAI" and .model.name == $name and .model.version == $version and any(.model.skus[]?; .name == $sku))
  ' <<<"$models" >/dev/null 2>&1; then capability "OpenAI model $model $version $sku" offered offered OK
  else capability "OpenAI model $model $version $sku" offered unknown unavailable; fi
  model_usage=$(az cognitiveservices usage list --location "$LOCATION" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || model_usage='[]'
  row=$(jq -r --arg name "OpenAI.$sku.$model" '
    [.[] | select((.name.value // "" | ascii_downcase) == ($name | ascii_downcase))
      | [(.currentValue | tonumber | floor), (.limit | tonumber | floor)] | @tsv][0] // empty
  ' <<<"$model_usage" 2>/dev/null) || row=""
  IFS=$'\t' read -r current limit <<<"$row"
  if [[ "$current" =~ ^[0-9]+$ && "$limit" =~ ^[0-9]+$ ]]; then
    free=$((limit - current))
    if [ "$free" -ge "$capacity" ]; then capability "OpenAI.$sku.$model quota" "$capacity" "$free" OK
    else
      capability "OpenAI.$sku.$model quota" "$capacity" "$free" insufficient
      advice+="Request at least $((capacity - free)) additional OpenAI.$sku.$model quota in $LOCATION."$'\n'
    fi
  else
    capability "OpenAI.$sku.$model quota" "$capacity" unknown unavailable
    advice+="Verify or request at least $capacity free OpenAI.$sku.$model quota in $LOCATION."$'\n'
  fi
  local_provider=$(az provider show --namespace Microsoft.AzureStackHCI --expand resourceTypes/locations --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || local_provider='{}'
  if jq -e --arg location "$local_location" '
    any(.resourceTypes[]?; (.resourceType | ascii_downcase) == "clusters" and
      any(.locations[]?; (ascii_downcase | gsub("[^a-z0-9]"; "")) == ($location | ascii_downcase | gsub("[^a-z0-9]"; ""))))
  ' <<<"$local_provider" >/dev/null 2>&1; then capability "Azure Local clusters in $local_location" offered offered OK
  else capability "Azure Local clusters in $local_location" offered unknown unavailable; fi
  if [ "$MODE" = check ]; then
    if ! resources="$(regional_template_resource_types)"; then
      capability "Compiled regional resource types (${resources:-unknown template})" available unavailable unavailable
      return
    fi
    declare -A regional_metadata=()
    while IFS='|' read -r provider resource_type; do
      if [ -z "${regional_metadata[$provider]+set}" ]; then
        regional_metadata[$provider]="$(az provider show --namespace "$provider" \
          --expand resourceTypes/locations --subscription "$SUBSCRIPTION" -o json 2>/dev/null)" ||
          regional_metadata[$provider]='{}'
      fi
      regional=${regional_metadata[$provider]}
      registration="$(jq -er --arg type "$resource_type" --arg location "$LOCATION" '
        ($type | ascii_downcase) as $requested |
        [.resourceTypes[]? | select(
          (.resourceType | type) == "string" and
          ((.resourceType | ascii_downcase) as $registered |
            $requested == $registered or ($requested | startswith($registered + "/")))
        )] | max_by(.resourceType | length) // empty |
        .resourceType as $matched | .locations as $locations |
        (if $locations == null or $locations == [] then "global"
         elif ($locations | type) != "array" or any($locations[]; type != "string") then "unavailable"
         elif all($locations[]; (ascii_downcase | gsub("[[:space:]]"; "")) == "global") then "global"
         elif any($locations[]; (ascii_downcase | gsub("[^a-z0-9]"; "")) ==
           ($location | ascii_downcase | gsub("[^a-z0-9]"; ""))) then "offered"
         else "unavailable" end) as $available |
        [$matched, $available] | @tsv
      ' <<<"$regional" 2>/dev/null)" || registration=""
      matched="" available=unavailable
      [ -z "$registration" ] || IFS=$'\t' read -r matched available <<<"$registration"
      label="$provider/$resource_type in $LOCATION"
      if [ -n "$matched" ] && [ "${matched,,}" != "${resource_type,,}" ]; then
        label+=" (registered as $provider/$matched)"
      fi
      if [ "$available" != unavailable ]; then
        capability "$label" offered "$available" OK
      else
        capability "$label" offered unavailable unavailable
      fi
    done <<<"$resources"
  fi
  [ -z "$advice" ] || printf '%s' "$advice"
}

github_available() {
  [ "$SKIP_GITHUB" -eq 0 ] && command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1
}

provider_state_before_deadline() {
  local provider="$1" remaining="$2"
  state=$(timeout "$remaining" az provider show --namespace "$provider" --subscription "$SUBSCRIPTION" \
    --query registrationState -o tsv --only-show-errors)
}

wait_for_providers() {
  local provider state index last_count=${#providers[@]} last_progress=$SECONDS
  local stall="${CP_STALL_SECONDS:-1200}" call_timeout="${CP_AZ_CALL_TIMEOUT:-120}"
  local -a pending
  while :; do
    pending=()
    for index in "${!providers[@]}"; do
      provider=${providers[$index]}
      if ! provider_state_before_deadline "$provider" "$call_timeout"; then
        echo "Provider registration timed out or could not be read; pending or unchecked: ${pending[*]} ${providers[*]:index}" >&2
        return 1
      fi
      [ "${state,,}" = registered ] || pending+=("$provider")
    done
    [ "${#pending[@]}" -eq 0 ] && return 0
    if (( ${#pending[@]} < last_count )); then
      last_count=${#pending[@]}
      last_progress=$SECONDS
    fi
    if (( SECONDS - last_progress >= stall )); then
      echo "Provider registration stalled: ${pending[*]}" >&2
      return 4
    fi
    printf '%s provider registration: waiting for %s; last reduction %ss ago\n' \
      "$(date -u +%H:%M:%SZ)" "${pending[*]}" "$((SECONDS - last_progress))"
    sleep 10
  done
}

inspect() {
  local provider state group identity principal client tags expected actual roles cred name subject var value variables credentials identities data app_id principal_name status identity_principal
  GAPS=0
  printf '| Provisioned item | Status |\n| --- | --- |\n'
  if [ "$NO_FEDERATION" -eq 1 ]; then
    if deployment_preflight; then :; else
      status=$?
      [ "$status" -eq 2 ] || status=2
      exit "$status"
    fi
  fi
  for provider in "${providers[@]}"; do
    state=$(az provider show --namespace "$provider" --subscription "$SUBSCRIPTION" --query registrationState -o tsv 2>/dev/null) || state=""
    if [ "${state,,}" = registered ]; then report "Provider $provider" OK; else report "Provider $provider" "${state:-unavailable}"; fi
  done
  group=$(az group show --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || group='{}'
  identity_from_group "$group" || return 1
  if jq -e --arg loc "$LOCATION" '(.id // "") != "" and ((.location // "" | ascii_downcase | gsub("[^a-z0-9]"; "")) == ($loc | ascii_downcase | gsub("[^a-z0-9]"; "")))' <<<"$group" >/dev/null 2>&1; then report "Resource group $RESOURCE_GROUP" OK
  else report "Resource group $RESOURCE_GROUP" missing-or-wrong-location; fi
  tags=$(jq -c '.tags // {}' <<<"$group")
  for data in "cpAzureLocalProviderObjectId:$AZURE_LOCAL_APP_ID:Azure Local" \
    "cpKubernetesRuntimeObjectId:$KUBERNETES_RUNTIME_APP_ID:Kubernetes Runtime"; do
    IFS=: read -r name app_id principal_name <<<"$data"
    if expected=$(object_id "$app_id"); then status=0; else status=$?; fi
    actual=$(jq -r --arg name "$name" '.[$name] // ""' <<<"$tags")
    if [ -z "$actual" ]; then
      printf '| Tag %s | missing (Tier B unavailable) |\n' "$name"
      tier_b_missing_tag_notice "$name" "$principal_name" "$status"
    elif [[ ! "$actual" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
      report "Tag $name" missing-or-incorrect
    elif [[ ! "$expected" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
      report "Tag $name" "present, not verified"
    elif [ "${actual,,}" = "${expected,,}" ]; then report "Tag $name" OK
    else report "Tag $name" missing-or-incorrect; fi
  done
  if [ "$NO_FEDERATION" -eq 1 ]; then
    printf '| Federated deployment identity | not required |\n'
    if jq -e '(.id // "") != ""' <<<"$group" >/dev/null 2>&1; then
      identities=$(az identity list --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || identities=''
      if ! jq -e 'type == "array"' <<<"$identities" >/dev/null 2>&1; then
        report "Existing federation trust" unavailable
      elif jq -e --arg name "$IDENTITY" 'any(.[]; .name == $name)' <<<"$identities" >/dev/null; then
        credentials=$(az identity federated-credential list --identity-name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || credentials=''
        if jq -e 'type == "array" and length == 0' <<<"$credentials" >/dev/null 2>&1; then
          report "Existing federation trust" OK
        elif jq -e 'type == "array"' <<<"$credentials" >/dev/null 2>&1 &&
          [ -n "$DEPLOYMENT_PRINCIPAL" ] &&
          identity_principal=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" \
            --subscription "$SUBSCRIPTION" --query principalId -o tsv 2>/dev/null) &&
          [ "${identity_principal,,}" = "$DEPLOYMENT_PRINCIPAL" ]; then
          # A deployment that signs in as the federated identity uses this trust; its subjects are
          # verified with the github-federation check, which knows the repository.
          printf '| Existing federation trust | in use by the signed-in identity; subjects not verified |\n'
        else
          report "Existing federation trust" present-or-unavailable
        fi
      else
        report "Existing federation trust" OK
      fi
    fi
    capabilities
    if [ "$GAPS" -ne 0 ]; then exit 1; fi
    return
  fi
  identity=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || identity='{}'
  principal=$(jq -r '.principalId // ""' <<<"$identity")
  client=$(jq -r '.clientId // ""' <<<"$identity")
  if [ -n "$principal" ] && [ -n "$client" ]; then report "Identity $IDENTITY" OK; else report "Identity $IDENTITY" missing; fi
  if get_repo_subjects; then
    credentials=$(az identity federated-credential list --identity-name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || credentials=''
    if credentials_trusted "$credentials"; then report "All federated credentials" OK
    else report "All federated credentials" foreign-or-unavailable; fi
    for data in "github-main:$SUBJECT_MAIN" "github-main-ids:$SUBJECT_IDS"; do
      name=${data%%:*}; subject=${data#*:}
      cred=$(az identity federated-credential show --name "$name" --identity-name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || cred='{}'
      if credential_correct "$cred" "$subject"; then report "Credential $name" OK; else report "Credential $name" missing-or-incorrect; fi
    done
  else
    report "GitHub repository subjects" unavailable
    report "Credential github-main" unavailable
    report "Credential github-main-ids" unavailable
  fi
  roles='[]'
  if [ -n "$principal" ]; then
    roles=$(az role assignment list --assignee-object-id "$principal" --all --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || {
      echo "Could not read deployment identity role assignments." >&2; exit 2
    }
    jq -e 'type == "array"' <<<"$roles" >/dev/null 2>&1 || {
      echo "Could not read deployment identity role assignments." >&2; exit 2
    }
  fi
  if role_condition; then
    for data in "Contributor|$RG_ID|" "Role Based Access Control Administrator|$RG_ID|$CONDITION" "Reader|$SUB_ID|"; do
      IFS='|' read -r name scope condition <<<"$data"
      if role_correct "$roles" "$name" "$scope" "$condition"; then report "Role $name at $scope" OK; else report "Role $name at $scope" missing-or-incorrect; fi
    done
  else report "Role definitions" unavailable; fi
  if [ "$SUBSCRIPTION_PURGE_ROLE" -eq 1 ]; then
    local purge_definition
    purge_definition=$(az role definition list --name "$PURGE_ROLE_NAME" --scope "$SUB_ID" \
      --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || {
      echo "Could not read the subscription purge role definition." >&2; exit 2
    }
    jq -e 'type == "array"' <<<"$purge_definition" >/dev/null 2>&1 || {
      echo "Could not read the subscription purge role definition." >&2; exit 2
    }
    if purge_role_definition_correct "$purge_definition"; then
      report "Custom role $PURGE_ROLE_NAME" OK
    else
      report "Custom role $PURGE_ROLE_NAME" missing-or-incorrect
    fi
    if role_correct "$roles" "$PURGE_ROLE_NAME" "$SUB_ID"; then
      report "Role $PURGE_ROLE_NAME at $SUB_ID" OK
    else
      report "Role $PURGE_ROLE_NAME at $SUB_ID" missing-or-incorrect
    fi
  fi
  if github_available; then
    variables=$(gh variable list --repo "$REPO" --json name,value 2>/dev/null) || variables='[]'
    for data in "AZURE_CLIENT_ID|$client" "AZURE_TENANT_ID|$TENANT" "AZURE_SUBSCRIPTION_ID|$SUBSCRIPTION" "AZURE_RESOURCE_GROUP|$RESOURCE_GROUP" "AZURE_LOCATION|$LOCATION"; do
      IFS='|' read -r var value <<<"$data"
      if [ -n "$value" ] && jq -e --arg name "$var" --arg value "$value" 'any(.[]; .name == $name and .value == $value)' <<<"$variables" >/dev/null 2>&1; then report "GitHub variable $var" OK; else report "GitHub variable $var" missing-or-incorrect; fi
    done
  elif [ "$SKIP_GITHUB" -eq 0 ]; then
    echo "GitHub variables not checked (not signed in)."
  else
    echo "GitHub variables skipped."
  fi
  capabilities
  if [ "$GAPS" -ne 0 ]; then exit 1; fi
}

setup() {
  local provider state local_id runtime_id principal client roles role scope condition existing attempt name subject cred
  local group_exists group identities credentials variables variable value
  local -a args
  preflight
  if [ "$NO_FEDERATION" -eq 0 ]; then
    get_repo_subjects
    printf 'GitHub federation will trust these subjects:\n%s\n%s\n' "$SUBJECT_MAIN" "$SUBJECT_IDS"
    if [ "$CONFIRM_SUBJECTS" -eq 0 ]; then
      if [ ! -t 0 ]; then echo "Confirm the trusted subjects with --confirm-subjects." >&2; return 1; fi
      printf 'Type yes to confirm these trusted subjects: '
      read -r answer || return 1
      [ "$answer" = yes ] || { echo "Trusted subjects not confirmed." >&2; return 1; }
    fi
    role_condition
  fi
  echo "Registering resource providers"
  for provider in "${providers[@]}"; do
    state=$(az provider show --namespace "$provider" --subscription "$SUBSCRIPTION" --query registrationState -o tsv --only-show-errors)
    if [ "${state,,}" != registered ] && [ "${state,,}" != registering ]; then
      az provider register --namespace "$provider" --subscription "$SUBSCRIPTION" --output none
    fi
  done
  wait_for_providers
  group_exists=$(az group exists --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o tsv)
  case "$group_exists" in
    true) group=$(az group show --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json)
      jq -e --arg loc "$LOCATION" '(.location // "" | ascii_downcase | gsub("[^a-z0-9]"; "")) == ($loc | ascii_downcase | gsub("[^a-z0-9]"; ""))' <<<"$group" >/dev/null ||
        { echo "The existing resource group has a different location." >&2; return 1; } ;;
    false) az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --subscription "$SUBSCRIPTION" --output none
      group=$(az group show --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json) ;;
    *) echo "Could not determine whether the resource group exists." >&2; return 1 ;;
  esac
  identity_from_group "$group" || return 1
  local_id=""
  runtime_id=""
  local local_status runtime_status
  if local_id="$(object_id "$AZURE_LOCAL_APP_ID")"; then local_status=0; else local_status=$?; fi
  if runtime_id="$(object_id "$KUBERNETES_RUNTIME_APP_ID")"; then runtime_status=0; else runtime_status=$?; fi
  args=(--set "tags.project=agents-on-the-critical-path" "tags.purpose=test")
  if [ "$NO_FEDERATION" -eq 0 ] || [ "$IDENTITY_EXPLICIT" -eq 1 ]; then
    args+=("tags.cpPipelineIdentityName=$IDENTITY")
  fi
  [ -z "$local_id" ] || args+=("tags.cpAzureLocalProviderObjectId=$local_id")
  [ -z "$runtime_id" ] || args+=("tags.cpKubernetesRuntimeObjectId=$runtime_id")
  if ! jq -e --arg local "$local_id" --arg runtime "$runtime_id" \
    --arg identity "$IDENTITY" --argjson identityRequired "$((1 - NO_FEDERATION + IDENTITY_EXPLICIT > 0))" '
    .tags.project == "agents-on-the-critical-path" and .tags.purpose == "test" and
    ($identityRequired == 0 or (.tags.cpPipelineIdentityName // "") == $identity) and
    ($local == "" or
      ((.tags.cpAzureLocalProviderObjectId // "" | ascii_downcase) == ($local | ascii_downcase))) and
    ($runtime == "" or
      ((.tags.cpKubernetesRuntimeObjectId // "" | ascii_downcase) == ($runtime | ascii_downcase)))
  ' <<<"$group" >/dev/null; then
    az group update --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" \
      "${args[@]}" --output none
  fi
  for data in "cpAzureLocalProviderObjectId:$local_id:$local_status:Azure Local" \
    "cpKubernetesRuntimeObjectId:$runtime_id:$runtime_status:Kubernetes Runtime"; do
    IFS=: read -r name value status principal_name <<<"$data"
    if [ -n "$value" ]; then
      printf '| Tier B tag %s | present |\n' "$name"
    elif jq -e --arg name "$name" '
      (.tags[$name] // "") | type == "string" and
      test("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
    ' <<<"$group" >/dev/null; then
      printf '| Tier B tag %s | present, not verified |\n' "$name"
    else
      printf '| Tier B tag %s | missing (Tier B unavailable) |\n' "$name"
      tier_b_missing_tag_notice "$name" "$principal_name" "$status"
    fi
  done
  if [ "$NO_FEDERATION" -eq 1 ]; then
    echo "Federation and deployment identity setup skipped."
    GAPS=0
    capabilities
    if [ "$GAPS" -ne 0 ]; then echo "Some capabilities could not be verified; review the table before deployment." >&2; fi
    return
  fi
  identities=$(az identity list --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json)
  jq -e 'type == "array"' <<<"$identities" >/dev/null
  if ! jq -e --arg name "$IDENTITY" 'any(.[]; .name == $name)' <<<"$identities" >/dev/null; then
    az identity create --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --location "$LOCATION" --subscription "$SUBSCRIPTION" --output none
  fi
  principal=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" --query principalId -o tsv)
  client=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" --query clientId -o tsv)
  [ -n "$principal" ] && [ -n "$client" ] || return 1
  credentials=$(az identity federated-credential list --identity-name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json)
  credentials_trusted "$credentials" || { echo "Unexpected or incorrect federated credentials exist; correct them before retrying." >&2; return 1; }
  for data in "github-main:$SUBJECT_MAIN" "github-main-ids:$SUBJECT_IDS"; do
    name=${data%%:*}; subject=${data#*:}
    if jq -e --arg name "$name" 'any(.[]; .name == $name)' <<<"$credentials" >/dev/null; then
      cred=$(jq -c --arg name "$name" '.[] | select(.name == $name)' <<<"$credentials")
      credential_correct "$cred" "$subject" || { echo "Credential $name exists with incorrect trust; correct it before retrying." >&2; return 1; }
    else
      az identity federated-credential create --name "$name" --identity-name "$IDENTITY" --resource-group "$RESOURCE_GROUP" \
        --subscription "$SUBSCRIPTION" --issuer "$ISSUER" --subject "$subject" --audiences "$AUDIENCE" --output none
    fi
  done
  roles=$(az role assignment list --assignee-object-id "$principal" --all --subscription "$SUBSCRIPTION" -o json)
  for data in "Contributor|$RG_ID|" "Role Based Access Control Administrator|$RG_ID|$CONDITION" "Reader|$SUB_ID|"; do
    IFS='|' read -r role scope condition <<<"$data"
    existing=$(jq -r --arg role "$role" --arg scope "${scope,,}" '[.[] | select(.roleDefinitionName == $role and ((.scope // "" | ascii_downcase) == $scope))] | length' <<<"$roles")
    if [ "$existing" -eq 1 ] && role_correct "$roles" "$role" "$scope" "$condition"; then continue; fi
    [ "$existing" -eq 0 ] || { echo "Role $role at $scope exists with an incorrect condition; correct it before retrying." >&2; return 1; }
    for attempt in 1 2 3 4 5 6; do
      args=(--assignee-object-id "$principal" --assignee-principal-type ServicePrincipal --role "$role" --scope "$scope" --subscription "$SUBSCRIPTION" --output none)
      if [ -n "$condition" ]; then args+=(--condition "$condition" --condition-version 2.0); fi
      if az role assignment create "${args[@]}"; then break; fi
      [ "$attempt" -lt 6 ] || return 1
      sleep "${BOOTSTRAP_RETRY_SECONDS:-20}"
    done
  done
  if [ "$SUBSCRIPTION_PURGE_ROLE" -eq 1 ]; then
    ensure_subscription_purge_role "$principal" || return 1
  fi
  if github_available; then
    variables=$(gh variable list --repo "$REPO" --json name,value)
    jq -e 'type == "array"' <<<"$variables" >/dev/null
    for data in "AZURE_CLIENT_ID|$client" "AZURE_TENANT_ID|$TENANT" "AZURE_SUBSCRIPTION_ID|$SUBSCRIPTION" "AZURE_RESOURCE_GROUP|$RESOURCE_GROUP" "AZURE_LOCATION|$LOCATION"; do
      IFS='|' read -r variable value <<<"$data"
      if ! jq -e --arg name "$variable" --arg value "$value" 'any(.[]; .name == $name and .value == $value)' <<<"$variables" >/dev/null; then
        gh variable set "$variable" --repo "$REPO" --body "$value"
      fi
    done
  elif [ "$SKIP_GITHUB" -eq 1 ]; then
    echo "GitHub setup skipped; set these repository variables manually:"
    printf 'AZURE_CLIENT_ID=%s\nAZURE_TENANT_ID=%s\nAZURE_SUBSCRIPTION_ID=%s\nAZURE_RESOURCE_GROUP=%s\nAZURE_LOCATION=%s\n' "$client" "$TENANT" "$SUBSCRIPTION" "$RESOURCE_GROUP" "$LOCATION"
  else
    echo "GitHub CLI is not signed in; set the five AZURE_* repository variables manually."
    printf 'AZURE_CLIENT_ID=%s\nAZURE_TENANT_ID=%s\nAZURE_SUBSCRIPTION_ID=%s\nAZURE_RESOURCE_GROUP=%s\nAZURE_LOCATION=%s\n' "$client" "$TENANT" "$SUBSCRIPTION" "$RESOURCE_GROUP" "$LOCATION"
  fi
  GAPS=0
  capabilities
  if [ "$GAPS" -ne 0 ]; then echo "Some capabilities could not be verified; review the table before deployment." >&2; fi
}

soft_deleted() {
  local kind data name location group
  echo "Soft-deleted resources in $LOCATION (review before running any purge command):"
  for kind in keyvault ai apim loganalytics; do
    case "$kind" in
      keyvault) data=$(az keyvault list-deleted --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || { echo "Could not list deleted Key Vaults."; continue; } ;;
      ai) data=$(az cognitiveservices account list-deleted --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || { echo "Could not list deleted AI accounts."; continue; } ;;
      apim) data=$(az apim deletedservice list --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || { echo "Could not list deleted API Management services."; continue; } ;;
      loganalytics) data=$(az monitor log-analytics workspace list-deleted-workspaces --subscription "$SUBSCRIPTION" -o json 2>/dev/null) || { echo "Could not list deleted Log Analytics workspaces."; continue; } ;;
    esac
    while IFS=$'\t' read -r name location group; do
      [ -n "$name" ] || continue
      printf '%s %s (%s)\n' "$kind" "$name" "$location"
      case "$kind" in
        keyvault) printf '  az keyvault purge --subscription %q --name %q --location %q\n' "$SUBSCRIPTION" "$name" "$location" ;;
        ai) if [ -n "$group" ]; then printf '  az cognitiveservices account purge --subscription %q --name %q --resource-group %q --location %q\n' "$SUBSCRIPTION" "$name" "$group" "$location"; else echo "  Resource group unavailable; inspect before purging."; fi ;;
        apim) printf '  az apim deletedservice purge --subscription %q --service-name %q --location %q\n' "$SUBSCRIPTION" "$name" "$location" ;;
        loganalytics) echo "  Workspace recovery or purge is not available in this command." ;;
      esac
    done < <(jq -r --arg loc "$LOCATION" '
      def from_id($key):
        (.id // "" | split("/")) as $parts
        | [range(0; ($parts | length)) | select(($parts[.] | ascii_downcase) == $key)] as $indices
        | if ($indices | length) > 0 then ($parts[$indices[0] + 1] // "") else "" end;
      .[] | (.location // .properties.location // from_id("locations")) as $location
      | select(($location | ascii_downcase | gsub("[^a-z0-9]"; "")) == ($loc | ascii_downcase | gsub("[^a-z0-9]"; "")))
      | [(.name // .serviceName // ""), $location, (.resourceGroup // .properties.resourceGroup // from_id("resourcegroups"))] | @tsv' <<<"$data")
  done
}

remove() {
  local group_exists group resources identities identity principal roles id stacks stack_names
  local vault_names vault backup_items backup_count backup_type backup_soft_deleted
  group_exists=$(az group exists --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o tsv) || return 1
  resources='[]'
  identity='{}'
  stacks='[]'
  stack_names=''
  vault_names=''
  case "$group_exists" in
    true)
      group=$(az group show --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json) || return 1
      identity_from_group "$group" || return 1
      resources=$(az resource list --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json) || return 1
      jq -e 'type == "array" and all(.[]; (.type | type) == "string" and (.type | length) > 0 and (.name | type) == "string" and (.name | length) > 0)' <<<"$resources" >/dev/null || {
        echo "Resource inventory is malformed; refusing removal." >&2; return 1
      }
      stacks=$(az stack group list --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" \
        --only-show-errors -o json) || {
        echo "Could not inspect deployment stacks; refusing removal." >&2; return 1
      }
      jq -e 'type == "array" and all(.[]; (.name | type) == "string" and (.name | length) > 0)' \
        <<<"$stacks" >/dev/null || {
        echo "Deployment stack inventory is malformed; refusing removal." >&2; return 1
      }
      stack_names=$(jq -r '.[].name' <<<"$stacks") || return 1
      vault_names=$(jq -r '.[] | select((.type | ascii_downcase) ==
        "microsoft.recoveryservices/vaults") | .name' <<<"$resources") || return 1
      identities=$(az identity list --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json) || return 1
      jq -e 'type == "array" and all(.[]; (.name | type) == "string" and (.name | length) > 0)' <<<"$identities" >/dev/null || {
        echo "Identity inventory is malformed; refusing removal." >&2; return 1
      }
      if jq -e --arg name "$IDENTITY" 'any(.[]; .name == $name)' <<<"$identities" >/dev/null; then
        identity=$(az identity show --name "$IDENTITY" --resource-group "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" -o json) || return 1
        jq -e '(.principalId | type) == "string" and (.principalId | length) > 0' <<<"$identity" >/dev/null || return 1
      fi ;;
    false) ;;
    *) echo "Could not determine whether the resource group exists." >&2; return 1 ;;
  esac
  principal=$(jq -r '.principalId // ""' <<<"$identity")
  echo "Removal preview: resource group $RESOURCE_GROUP and its resources, plus the identity's role assignments in the subscription."
  jq -r '.[] | "  \(.type) \(.name)"' <<<"$resources"
  if [ -n "$stack_names" ]; then
    printf 'Deployment stacks block resource group removal:\n'
    printf '  %s\n' "$stack_names"
    echo "Run ./deploy.sh down --all, then retry bootstrap --remove; --force does not bypass this check." >&2
    return 1
  else
    echo "Deployment stacks: none"
  fi
  while IFS= read -r vault; do
    [ -n "$vault" ] || continue
    for backup_type in AzureIaasVM MAB AzureStorage AzureWorkload; do
      backup_items=$(az backup item list --resource-group "$RESOURCE_GROUP" --vault-name "$vault" \
        --backup-management-type "$backup_type" --subscription "$SUBSCRIPTION" \
        --only-show-errors -o json) || {
        printf 'Could not inspect %s backup items in Recovery Services vault %s; refusing removal.\n' \
          "$backup_type" "$vault" >&2
        return 1
      }
      jq -e 'type == "array"' <<<"$backup_items" >/dev/null || {
        printf '%s backup item inventory for Recovery Services vault %s is malformed; refusing removal.\n' \
          "$backup_type" "$vault" >&2
        return 1
      }
      backup_count=$(jq -er 'length' <<<"$backup_items") || return 1
      if [ "$backup_count" -gt 0 ]; then
        backup_soft_deleted="$(jq -er 'any(.[]; (
          (.properties.resourceState // .resourceState // "") | ascii_downcase) == "softdeleted"
          or ((.properties.deleteState // .deleteState // "") | ascii_downcase) == "tobedeleted"
          or (.properties.isScheduledForDeferredDelete // .isScheduledForDeferredDelete // false))
          ' <<<"$backup_items")" || return 1
        if [ "$backup_soft_deleted" = true ]; then
          printf 'Recovery Services vault %s has %s %s backup item(s), including soft-deleted items.\n' \
            "$vault" "$backup_count" "$backup_type" >&2
        else
          printf 'Recovery Services vault %s has %s %s backup item(s).\n' \
            "$vault" "$backup_count" "$backup_type" >&2
        fi
        echo "Stop protection with delete backup data for the listed items, remove the vault, then retry bootstrap --remove." >&2
        return 1
      fi
    done
  done <<<"$vault_names"
  if [ -n "$principal" ]; then
    roles=$(az role assignment list --assignee-object-id "$principal" --all --subscription "$SUBSCRIPTION" -o json) || return 1
    jq -e 'type == "array" and all(.[]; (.id | type) == "string" and (.id | length) > 0 and
      (.scope | type) == "string" and (.scope | length) > 0 and (.roleDefinitionName | type) == "string")' <<<"$roles" >/dev/null || {
      echo "Role assignment inventory is malformed; refusing removal." >&2; return 1
    }
    jq -r --arg sub "${SUB_ID,,}" '.[] | select((.scope | ascii_downcase) as $s | $s == $sub or ($s | startswith($sub + "/"))) | "  \(.roleDefinitionName) at \(.scope)"' <<<"$roles"
  else roles='[]'; fi
  GAPS=0
  capabilities
  if [ "$YES" -eq 0 ]; then
    echo "Preview only; pass --yes to remove. A nonempty group also requires --force."
    soft_deleted
    return 0
  fi
  preflight
  if [ "$group_exists" = true ]; then
    # The bootstrap identity itself is the one resource expected in an otherwise empty group.
    if [ "$FORCE" -eq 0 ] && jq -e --arg identity "${IDENTITY,,}" 'any(.[];
      ((.type // "" | ascii_downcase) as $type | (.name // "" | ascii_downcase) as $name
      | (($type == "microsoft.managedidentity/userassignedidentities" and $name == $identity) or
         ($type == "microsoft.managedidentity/userassignedidentities/federatedidentitycredentials" and
          ($name | startswith($identity + "/")))) | not))' <<<"$resources" >/dev/null; then
      echo "Resource group contains other resources; use --force to delete it." >&2
      return 1
    fi
  fi
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    az role assignment delete --ids "$id" --subscription "$SUBSCRIPTION"
  done < <(jq -r --arg sub "${SUB_ID,,}" '.[] | select((.scope | ascii_downcase) as $s | $s == $sub or ($s | startswith($sub + "/"))) | .id' <<<"$roles")
  if [ "$group_exists" = true ]; then
    az group delete --name "$RESOURCE_GROUP" --subscription "$SUBSCRIPTION" --yes
  fi
  soft_deleted
}

case "$MODE" in
  setup) setup ;;
  check) inspect ;;
  remove) remove ;;
esac
