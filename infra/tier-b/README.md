# Tier B nested Azure Local

This layer creates one LocalBox host VM and the Azure resources it needs to
build a two-node Azure Local instance inside Hyper-V. Tier B is the
costlier, on-demand check described in
[test environment section 12.4](../../docs/12-test-environment.md#124-recommended-strategy-test-tiers).
It exercises the `azure-local` adapter against Azure Local instead of using
the cloud site as a substitute.

## Prerequisites

The subscription owner must run
[`scripts/bootstrap-tier-b.sh`](../../scripts/bootstrap-tier-b.sh) once after
the test subscription bootstrap. This registers every resource provider that
the Tier B commands check and writes the Azure Local resource provider and
Kubernetes runtime object IDs to the test resource group tags. The Tier B
commands require both tags and do not query the tenant directory.

The host VM uses a system-assigned identity with Contributor, Azure Stack HCI
Administrator, Reader, Key Vault Data Access Administrator, Key Vault Secrets
Officer, Key Vault Contributor, Storage Account Contributor, Azure Connected
Machine Onboarding and Azure Connected Machine Resource Administrator at
resource-group scope. These rights are scoped to this test resource group.
Owner is deliberately not granted. Owner would allow the VM identity to assign
arbitrary roles, which is not required by the deployment.

## Network and region

The host has outbound connectivity through a NAT gateway and no inbound public
IP address or allow rule. The Tier B virtual network peers with the platform
virtual network. The nested domain controller uses the platform DNS resolver,
which also resolves private endpoint names used by the later adapter
deployment.

The host and its network use the resource group's region. The Azure Local
instance registers in one of LocalBox's supported instance regions. The
default is `westeurope`.

## Run lifecycle

Only one Tier B run can exist in the resource group at a time because LocalBox
uses fixed Azure Local resource names.

1. `/azure tier-b-up <run> [<instance region>]` deploys the host and waits for
   its bootstrap extension to succeed, then removes the extension. The command
   deadline is 60 minutes.
   The nested build then takes about five to six hours.
2. `/azure tier-b-status <run>` reports the allowlisted progress and state
   fields without exposing logs or credentials. Its deadline is 15 minutes.
3. `/azure tier-b-down <run>` removes the LocalBox resources, the host stack
   and role assignments for the LocalBox principals, then disables the
   temporary password secret. Its deadline is 60 minutes.

After the host deployment succeeds, `/azure tier-b-site-up <run> <release
version>` deploys the Azure Local adapter in three resumable stages: create
the nested cluster and SQL VM, stage operator and workload secrets through
cluster connect, then apply the platform configuration with workload releases
suspended. Once the `platform` Flux configuration is `Compliant`, it applies
the same release with reconciliation enabled and waits for every Flux
configuration to become `Compliant`. The command stops before its 120-minute
workflow limit, with a 110-minute internal deadline, and prints a continuation
command when there is not enough time to finish.

Use `/azure tier-b-status <run>` to inspect site progress and
`/azure tier-b-site-down <run>` to remove the site stack, SQL image, run-specific
registry token and SQL administrator secret. `/azure tier-b-down <run>` also
removes the site first when it is still present.

Every run must end with `/azure tier-b-down <run>`. The indicative cost is
about USD 29 to 40 for an eight to ten hour run, for the host VM only.

The host carries no governance exemption tags: with both `CostControl` and
`SecurityControl` set to `Ignore` on the host VM, the pinned scripts write
these tags to every Key Vault, storage account and managed disk in the resource
group.

## Risks

Jumpstart LocalBox is in maintenance mode. LocalBox downloads its Azure Local
disk images from hosted storage, which has failed intermittently
([upstream issue 3580](https://github.com/microsoft/azure_arc/issues/3580)).
Virtual deployments are for evaluation and education, not production, and
are not supported for production use.

## Attribution

This template follows the pinned
[LocalBox source](https://github.com/microsoft/azure_arc/tree/7d50a3e0f50800527909a725b3dcda5d1217178f/azure_jumpstart_localbox)
where its VM, disk and bootstrap configuration applies. LocalBox's upstream
scripts are fetched from that commit at deployment time and are not copied
into this repository.

LocalBox is part of `microsoft/azure_arc`, Copyright (c) Microsoft
Corporation. All rights reserved. It is distributed under the MIT License.
See the upstream
[LICENSE](https://github.com/microsoft/azure_arc/blob/7d50a3e0f50800527909a725b3dcda5d1217178f/LICENSE).

---

Reviewed and curated with the help of AI.
