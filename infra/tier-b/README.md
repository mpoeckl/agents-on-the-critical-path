# Tier B nested Azure Local

This layer creates one LocalBox host VM and the Azure resources it needs to
build a two-node Azure Local instance inside Hyper-V. Tier B is the
costlier, on-demand check described in
[test environment section 12.4](../../docs/12-test-environment.md#124-recommended-strategy-test-tiers).
It exercises the `azure-local` adapter against Azure Local instead of using
the cloud site as a substitute.

## Prerequisites

The subscription owner must run
[`scripts/bootstrap-test-subscription.sh`](../../scripts/bootstrap-test-subscription.sh).
This registers every resource provider that the Tier B commands check and writes
the Azure Local resource provider and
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

1. `/azure tier-b-up <run> [<instance region>] [--force]` deploys the host and
   waits for its bootstrap extension to succeed, then removes the extension.
   The command deadline is 110 minutes. Its progress-based bootstrap wait
   considers the operation stalled after 1200 seconds without a change;
   `CP_STALL_SECONDS` overrides that limit. The host's administrator password
   is a Key Vault reference, so the command refuses before any change unless
   the platform vault allows template deployment.
   `--force` reapplies a host stack only when its bootstrap extension is
   confirmed failed, no `AzLHOST1` or `AzLHOST2` Arc machine exists and no
   `localboxcluster` deployment settings exist. The stack tag records the
   Key Vault secret version from the original secret creation response, and
   every reapply uses that exact version without creating another password.
   If the version or safety evidence is unavailable, remove the run with
   `./deploy.sh tier-b-down <run>`.
   The nested build then takes about five to six hours.
2. `/azure tier-b-status <run>` reports the allowlisted progress and state
   fields without exposing logs or credentials. Its deadline is 15 minutes.
   It also lists the power operations of the host VM from the activity log
   of the last two days, with the kind of caller but never its name, the
   auto-shutdown schedules in the resource group and the policy assignments
   whose names refer to shutting down machines. The Tier B host is not covered
   by the nightly stop; that stop applies to regular VMs, including Tier A nodes.
   For failed validation and deployment steps it prints a fixed category of
   the step's detail, never the detail itself. It also lists the shared key
   access, public network access, default network rule and minimum TLS
   version of the LocalBox storage account, which holds the cloud witness of
   the two-node instance, the writes to that account in the last day with
   the kind of caller, and the policy assignments that refer to storage or
   key-based access.
3. `/azure tier-b-down <run>` removes the LocalBox resources, including the
   resources on the `jumpstart` custom location, the `localb<hex>` attestation
   provider and the run's top-level Arc SQL Server instances. Provisioned
   clusters, network interfaces and virtual machines are removed before gallery
   images, storage containers and logical networks. The custom location,
   resource bridge, Azure Local cluster and host stack remain while projected
   resources block their removal. Storage containers and logical networks have
   a 900-second default deletion wait, bounded by the command deadline.
   The `jumpstart` name in a resource's extended location identifies it even
   after the custom location is deleted.
   Arc SQL instances named `sql-t<run without r>` or `sql-tb<run without r>`,
   including names with an underscore suffix, are removed after the cluster
   and before the machines; their databases go with them. It then removes the
   host stack, which deletes the host machine with its network and disks,
   and makes one more ranked removal pass over all remaining targets within
   the 60-minute command deadline. It then removes the role assignments of
   the LocalBox principals and disables the temporary password secret.
   Success follows the final state: no target and no host stack may remain,
   even if the first pass had failures. Otherwise every remaining target and
   host stack is listed and cleanup fails. At a deadline with resources still
   blocking removal, the command exits 75 and prints the resume command in its
   `RESULT` line. Rerun `./deploy.sh tier-b-down <run>`.
   For an orphan with no custom location or bridge, the command lists management
   locks, tries the resource-specific Azure CLI delete and then an ordinary Azure
   Resource Manager delete. It does not remove locks. If both deletes are refused,
   remove the resource in the Azure portal and open a support request if the
   provider refuses. Role assignment removal or secret disable failures still
   fail the command. The per-run administrator secrets remain disabled in the
   platform vault until an operator deletes them under the retention policy.
   `./deploy.sh soft-deleted` lists deleted LocalBox vaults for manual review;
   the purge command does not remove them based on their names alone.
   If the update of the secret is refused, it
   replaces the secret with a disabled random value. It lists role
   assignments without principal names, so it needs no directory access.

After the host deployment succeeds, `/azure tier-b-site-up <run> <release
version>` requires a deployed host, succeeded platform and cloud-zone stacks,
an existing release, and a platform vault that allows template deployment. It
checks the release and the pinned Kubernetes and extension versions before
making Azure changes. A new instance provisions the node images of the offered
Kubernetes versions after its deployment, so when the pinned version is offered
but its Linux image is not ready, the command waits until it is ready or its
readiness has not changed for 3600 seconds. `CP_KUBERNETES_IMAGE_STALL_SECONDS`
overrides that stall window.
The regional listing of extension versions is not available everywhere; when an
earlier attempt left a connected cluster, the command checks the pinned
networking extension version against the versions that Azure offers for that
cluster before it applies the site stack again, and stops with the offered
versions when the pin is not among them.

For regional extension listings, `InvalidResourceType`,
`InvalidApiVersionParameter` and `NoRegisteredProviderFound` mean that the
listing is unavailable. The command reports the listing as unavailable and lets
the site deployment validate the pinned version. `ResourceNotFound` is not
listing-unavailable evidence; it remains a failed listing read.
On the first site deployment, by contrast, `ResourceNotFound` from the initial
site stack read is expected: it is handled as `not-found`, and the command
reports that it is preparing a new deployment rather than failing the run.

Before each site stack apply, the command waits for an existing SQL Server
extension operation to reach a terminal provisioning state. It
reports the state without settings and does not delete the extension. If a
stack apply fails with `HCRP409` on that extension, the command waits again and
repeats the apply. At the maximum run time, the command exits 75 and prints the
resume command in its `RESULT` line; the operator reruns it.

The SQL Server extension wait reports state changes with elapsed seconds, for
example `Creating (elapsed 60s)` and `Succeeded (elapsed 120s)`. It stalls after
3600 seconds without a state change; `CP_SQL_EXTENSION_STALL_SECONDS` overrides
that limit. Azure CLI
privacy notices and ordinary output are filtered out, settings are not printed,
and the same first-deployment JSON privacy filtering is used for aksarc reads.

The site stack, connected cluster, SQL VM and Flux readiness waits are
progress-based and consider an operation stalled after 1200 seconds without
progress. `CP_STALL_SECONDS` overrides this limit. The SQL gallery image import
tracks increasing progress percentage or downloaded size and considers it
stalled after 1800 seconds without progress; `CP_IMAGE_STALL_SECONDS` overrides
that limit. Recognised transient failures of safe Azure CLI reads and idempotent
writes in `tier-b-up`, `tier-b-site-up` and `tier-b-status` are retried up to
three times, for at most four attempts, with pauses of 30, 60 and 120 seconds,
within the command and wait deadlines. Non-idempotent Azure changes are not
replayed.

For the site stack apply and resume waits, non-final operations in the deployment
and its nested deployments count as activity even without a state change. Only
an unchanged wait with no active operation can stall. An active operation
continues until it reaches a terminal state or the command reaches its maximum
run time. Progress names at most five active operations; stop
reports list active and failed operations with resource type, short name, state,
duration and status code, masked and without status messages.

At the maximum run time, `tier-b-up` and `tier-b-site-up` exit 75 and print
the resume command in their `RESULT` line. The operator reruns the command;
Azure operation state remains the source of truth.

Tier B selects `./azure-local-test` in the signed platform artefact. This
layout combines the Azure Local configuration with the test namespace and
the resources needed for the CPU model release. Production Azure Local sites
select `./azure-local` and do not receive those test resources. Build a release
containing the test layout before deploying the site; earlier platform
artefacts contain only the cloud layout.

In production, the operator configures SQL Server inside the Azure Local VM
before workload releases are resumed. The Tier B command takes the operator's
role for this setup because the local-data provisioning job needs a configured
SQL login, network access and a trusted server certificate. It performs the
configuration through Run command on Azure Arc-enabled servers, which is in
preview.

The adapter runs in resumable stages:

1. Create the logical network, connected cluster, load balancer and SQL VM
   with `configureCluster` set to `false`.
2. Connect to the cluster through Azure Arc, wait up to 15 minutes until the
   Azure RBAC administrator assignment created with the cluster takes effect,
   stage the operator CA and workload secrets, and retain the generated SQL
   administrator password only as a short-lived Key Vault secret. A resumed
   run renews the registry pull credential, which expires after three days,
   and keeps the other staged secrets.
3. Apply the shared cluster configuration with `configureCluster` set to
   `true` and `releasesSuspended` set to `true`, then wait for the `platform`
   Flux configuration to become `Compliant`.
4. Create a new 90 day server certificate in `local-data` from the `local-ca`
   ClusterIssuer. Each run that reaches SQL configuration creates a new
   certificate. The command reads the SQL administrator password from
   `local-data/sql-admin`, creates a temporary PFX, and configures the Windows
   SQL Server VM through the Azure Arc Run Command API. The command protects
   secret parameters, prints only allowlisted configuration results and
   removes the temporary certificate resources after configuration. A failed
   step prints its error code, the script line, the exception type and the
   command, never the error message, which can repeat parameter values. A new
   run command can be unreadable for a short time after it is created, so
   the command repeats failed status reads until five minutes pass without
   a successful read (`TIER_B_SITE_RUN_COMMAND_READ_SECONDS`, default 300)
   or the command budget ends, whichever comes first. It then reports the
   run command as unavailable with only the error code of the last read.
   A missing `LoginMode` registry value is treated as Windows authentication
   only; the login step writes mixed authentication mode as a DWORD.
5. Resume the same site stack with `configureCluster` set to `true` and
   `releasesSuspended` set to `false`. The command finishes only when the site
   stack has succeeded, the cluster is connected, the SQL VM and its Arc
   machine are ready, and every Flux configuration is `Compliant`.

Running the command again with another release version updates an existing
site to that release: it applies the platform configuration of the requested
release with the workload releases suspended, configures SQL Server again and
then resumes the releases. A run with the deployed release continues where the
previous run stopped.

The VM retains the `cpadmin` login, mixed authentication, TCP port 1433, the
inbound firewall rule limited to the logical network and pod range, and the
new server certificate with its private key. The temporary PFX, its password
and the Kubernetes certificate resources are removed from the runner and
cluster.

The Tier B end-to-end ingress check uses Azure Arc Run Command on the SQL
Server VM to verify TLS reachability from the operator network. It also checks
whether the pod network is refused by the ingress source ranges. The pod-network
row is informational: `externalTrafficPolicy: Local` preserves the client
address, so a pod-network refusal does not establish whether the operator
network can reach the gateway. The final verdict is based on the operator node
probe. The temporary run command and probe job are removed afterwards.

When the operator probe does not return `yes tls-ok`, the masked ingress
diagnosis also reports the Service's `externalTrafficPolicy` and
`internalTrafficPolicy`, one `ready-endpoint-node` line per ready,
non-terminating EndpointSlice endpoint, and `announcing-node` from the matching
`servicel2statuses.metallb.io` status in `kube-system`, or `unavailable` if it
cannot be read. Node names pass through `safe_name`.
`announcing-node-hosts-endpoint=yes|no|unknown` states whether the announcing
node hosts a ready endpoint; missing node evidence gives `unknown`.

The Tier B gateway uses workload identity because the test pipeline cannot
register an application; the adapter enables the OIDC issuer and workload
identity when the cluster is created. This AKS enabled by Azure Arc feature is
in preview, so this test does not exercise the default certificate credential.
At the maximum run time, the command exits 75 and prints the resume command in
its `RESULT` line. The operator reruns it.

Run `/azure tier-b-e2e <run>` after the site releases are resumed and every
Flux configuration is compliant. The command temporarily adds the test
release, runs the test tools through Azure Arc cluster connect, and removes
the release and temporary resources on exit. Partner submission runs on the
platform build machine because its managed identity can reach both the
platform vault private endpoint and the public partner gateway. The command
grants that identity access to only the three partner test secrets for the
submission, then removes those role assignments and deallocates the machine
if it started it.

The exchange queues are shared by all sites. A cloud site with a release
configuration would compete for the same flow messages, so the end-to-end
command refuses to run while such a site exists. Remove it with
`/azure site-down <run>` first.

The nested network follows LocalBox's AKS configuration: switch
`ConvergedSwitch(compute_management)`, VLAN 110, prefix `10.10.0.0/24`,
gateway `10.10.0.1`, DNS `192.168.1.254`, node pool `10.10.0.101` to
`10.10.0.199` and control plane `10.10.0.5`. SQL uses `10.10.0.15` in its
own logical-network pool entry; the MetalLB range is `10.10.0.20` to
`10.10.0.29`. The SQL and MetalLB addresses are outside the node pool and
inside LocalBox's unused VIP range. The SQL address has its own single-address
pool entry because Azure Local assigns static VM addresses from the logical
network's IP pools; the node pool is the first entry, as the AKS validation
reported too few free node addresses with the SQL entry first. The documented
exception for DNS and gateway addresses on Azure Local 2607 does not apply to
the SQL address
([logical network guidance](https://learn.microsoft.com/en-us/azure/azure-local/manage/create-logical-networks?view=azloc-2607)).

The Tier B site omits the Azure Policy extension and the approved-registry
assignment: the extension service refused every version tried (1.17.1 and
1.21.0) for the nested AKS on Azure Local cluster with Kubernetes 1.33.5, and a
refused extension fails every later update of the site stack. The admission
policies of the platform source still verify image signatures and the registry
of every unit image. `/azure tier-b-site-diagnostics <run>` lists the extension
versions that Azure offers for the cluster.

`/azure tier-b-policy-check <run>` uses the digest-pinned `tier-a-tests`
release image for its probe in `tier-a-tests`. Before creating the temporary
assignment, it checks that the same pod is admitted by a server-side dry run.
The result table reports `probe admitted without constraint` as Yes, No or
Not run. The assignment allows the other release images and excludes the probe
image; the check then requires a denial by its Gatekeeper constraint and removes
the assignment on exit. Do not run this check while a Tier A test job runs in
`tier-a-tests`, because the temporary assignment denies that job's image.

`/azure tier-b-k8s-upgrade <run> [<version>]` upgrades the control plane and
node pools to an offered Kubernetes version, then reports their versions, Arc
connection and Flux compliance. A node pool without its own reported version
shows the control plane version as inherited. Read failures identify the step
and, when available, a safe error code. The upgrade wait treats 3600 seconds
without a change in cluster, pool or available node progress as stalled;
`CP_UPGRADE_STALL_SECONDS` overrides this limit. Run it as the last test on a site,
followed by `/azure tier-b-e2e <run>`, before removing the site. The site stack
retains its pinned version, so a later `/azure tier-b-site-up` over the upgraded
cluster is not supported.

Use `/azure tier-b-status <run>` to inspect host and site progress, including
whether workload releases are suspended, the compliance of every Flux
configuration and the Flux objects that are not compliant, with their `Ready`
condition.
When a wait for Flux compliance ends without success, `/azure tier-b-site-up`
prints the same objects and, read through the cluster-connect proxy, the pods
and Flux objects that are not ready and the latest warning events of the
cluster. Diagnostic messages mask tokens, identifiers, IPv4 addresses and long
encoded values; container logs and terminated container messages are not printed.
`/azure tier-b-site-diagnostics <run>` reports the same at any time without
changing the site. For each model server container that restarts or is not
ready, it reads up to 2000 lines of the previous log, or the current log if
that read fails. It prints the first 25 failure lines, the first 15 non-failure
platform and memory lines, and the last 40 lines in log order, masked and cut
at 240 characters. The model server pods mount no credentials and no service
account token, so the model server log is the only container log that a command
prints. The command also reports Container insights records in the platform
workspace over the last two hours, by table: counts and newest times for the
cluster, and counts for all clusters, without content, and the cluster's records
per hour over the last day. The report also shows Kubernetes audit records
alongside Container insights records. It also reports the workspace's daily ingestion
cap, ingestion status and next reset, and the billable volume of the last 24
hours for the ten largest data types: when the cap is reached, every table
stops at the same time until the reset.
On 14 December 2026, the corrected read confirmed that the connected cluster's
`kubernetes-audit` setting enabled `kube-audit-admin` for the platform workspace.
The preceding 24 hours had 545 records in the case-sensitive Log Analytics table
`ArcK8sAuditAdmin`; `ArcK8sAudit` and `ArcK8sControlPlane` were empty and
`AzureDiagnostics` was absent. This table evidence is consistent with the
`Dedicated` destination configured by the site template. The extension and
category response alone do not prove audit delivery; the resource-specific
table evidence is required.
For the Container insights agent it reports the Azure Monitor extension's state,
version, setting names and status codes, each associated data collection rule
with its streams, whether it names an endpoint and its transformed flows, and,
through the proxy, the agent's workloads, pods, last terminations, probe
messages and events with the masked script that a cloud site runs on its node,
without log lines or configuration values.
`/azure tier-b-site-down <run>` removes the site stack, the site's Arc SQL
Server instances after its SQL Server VM, waiting for each instance to disappear
and checking again for late registrations, the SQL image import disk,
run-specific registry token and temporary SQL administrator secret, while
retaining the reusable SQL gallery image. `/azure tier-b-down <run>` also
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
