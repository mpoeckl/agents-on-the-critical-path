# Cloud site adapter

The cloud site adapter creates one isolated Tier A test site per run. A run
uses the `lean` profile: a site virtual network and node subnet, bidirectional
peerings with the persistent platform and cloud-zone networks, one NAT gateway,
a K3s virtual machine without a public address, run-scoped identities and the
shared Arc cluster configuration when a release is requested. Every deployment
is contained in the site resource group, except the two remote VNet peerings
and role assignments on platform resources. Those are created at their
individual resource scopes and removed with the run.

The cloud stack reads the platform output `telemetryDataCollectionEndpointId`
as `CP_DATA_COLLECTION_ENDPOINT_ID` and passes it to the shared cluster
configuration. The resulting Container Insights rule and configuration
association let its agent retrieve its settings through the platform Azure
Monitor private link scope. The optional `dataCollectionEndpointId` parameter
defaults to empty for adapters that do not use the platform endpoint.

The site commands also read `telemetryDataCollectionRuleId`,
`telemetryLogsEndpoint`, `telemetryTracesEndpoint` and
`telemetryMetricsEndpoint` from `cp-platform` whenever they are present.
`/azure site-up` requires all four outputs and reports that `/azure platform-up`
must be run if one is missing; the other site commands pass empty values when
an output is absent. The data collection rule scopes the collector's role
assignment, the three endpoints go to the `telemetry-collector` release
configuration, and in proxy mode the hosts of the logs and metrics endpoints
join the proxy bypass list, so that the collector reaches them through the
platform private endpoint.

The Bicep stack is `cp-site-<run>`. It adds the `run`, `layer`, `profile` and
`createdAt` tags to resources that support tags. For resources that do not
support tags, including role assignments and remote peering resources, their
name or scope is tied to the run-specific identity or run ID.

## Deploy and remove

`./deploy.sh site-up <run> [<release version>] [<profile>]` first installs the pinned
`connectedk8s`, `k8s-configuration` and `k8s-extension` Azure CLI extensions,
verifies that `cp-platform` and `cp-cloud` succeeded, selects stale runs and
checks the site before removing them. After the sweep, it checks again for
conflicting peerings before creating resources. It waits for any other site
stack operation to finish. It requires the first-boot renderer at
`infra/sites/cloud/first-boot/render.sh`; tests can set
`CP_FIRST_BOOT_RENDERER` to a fake executable.
The extension versions default to `1.11.6`, `2.3.0` and `1.9.5` respectively.
They can be set with `CP_CONNECTEDK8S_EXTENSION_VERSION`,
`CP_K8S_CONFIGURATION_EXTENSION_VERSION` and `CP_K8S_EXTENSION_VERSION`.
Before writing run secrets or creating the site stack, it checks the profile's
VM quota and SKU availability, Trusted Launch support, pinned image
availability and required resource-provider registration. A failed check stops
before any secret PUT or resource creation.

When cluster configuration is enabled, `CP_RELEASE_ARTEFACT_OVERRIDES` may
select a non-empty tag for an application namespace. The value is an object
mapping namespace names to objects containing only `tag`; all other release
namespaces continue to use the signed release digest or tag. The
`release-check` override is used only temporarily by
`/azure release-signature-check <run>`. That command proves that Flux refuses
the release copy with an invalid signature, keeps the marker and applied
revision unchanged, and restores the configuration afterwards.

`/azure release-admission-check <run>` uses the same temporary override for
the two validly signed admission probe copies. It checks that admission refuses
the other unit's image and that the `release-check` Flux identity cannot change
the `restrict-unit-images` policy, then restores the release configuration.
The command records only refusal reason codes and policy state, not the
Kubernetes or Flux messages. After each probe it waits up to 20 minutes, within
its deadline of 70 minutes, until every Flux configuration of the site is
compliant again; a wait that ends without the expected state prints the
compliance of each Flux configuration and the state of the release check
source, as names, states and reason codes.

The command deploys the site in phase one and configures the cluster in phase
two:

`/azure telemetry-canary-check <run>` runs the telemetry canary from the suspended
`workflow-host` job and the cloud Container Apps job. Each probe sends filtered
positive controls and raw OTLP controls alongside the canary fields. The check
requires controls in `OTelSpans`, `OTelLogs` and the Azure Monitor workspace
Prometheus API before scanning those tables, Container Insights and Container
Apps monitoring tables. It allows up to 25 minutes for delivery, then waits a
further five minutes before scanning. One run ingests a few kilobytes, well
inside the workspace's daily cap. For the Prometheus queries, the pipeline
identity holds Monitoring Data Reader on the Azure Monitor workspace only
while the check runs. The command obtains its Log Analytics and Prometheus
tokens at the start, because the pipeline's federated sign-in cannot obtain a
token for a new audience after five minutes, and it lists role assignments
without principal names, so it needs no directory access.

The check uses `union isfuzzy=true` for controls in `OTelSpans` and
`OTelLogs`, then scans `OTelSpans`, `OTelLogs`, `OTelEvents` and `OTelResources`
with `pack_all()` so every documented table column is checked. The scan maps
span `Name` and `OperationName`, `OTelEvents.Name`, `OTelLogs.EventName`,
log `Body`, `Attributes`, `ResourceAttributes` and span `StatusMessage`
explicitly; an undocumented column fails the check. The accepted schemas come from the Azure Monitor
references for [OTelSpans](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/otelspans),
[OTelLogs](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/otellogs),
[OTelEvents](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/otelevents)
and [OTelResources](https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/otelresources).

Prometheus controls select `cp.count`, `cp.count_total`, `cp_count` or
`cp_count_total` from the metric names returned by Azure Monitor, then query
each name with either `cp.run_id` or `cp_run_id` as the run ID label. The
quotes around `cp.run_id` are required for dotted label names. When controls
do not arrive, the check reports the status and last failure code of the
workspace, metric names and metric series queries, and up to 20 metric names
starting with `cp`, without query error messages or series values. The scan
queries each metric name with an exact `__name__` matcher and accepts each
allowlisted metric and attribute name in its original or underscore form,
including the metric `_total`, `_sum`, `_count` and `_bucket` forms. The
[OpenTelemetry PromQL guidance](https://learn.microsoft.com/en-us/azure/azure-monitor/metrics/prometheus-opentelemetry-best-practices)
queries counters by their original names and histograms through their
`_sum`, `_count` and `_bucket` series. It also shows
`Microsoft.resourceid` as an Azure Monitor label. The documented target labels
`job` and `instance` are described in the
[Azure Monitor Prometheus overview](https://learn.microsoft.com/en-us/azure/azure-monitor/metrics/prometheus-metrics-overview),
and histogram buckets use `le`. Only these Azure labels and the allowlisted
attribute labels are accepted. The guidance does not specify whether the
instrument units `USD` and `{token}` add further metric-name suffixes. Such
names are not accepted and make the check fail visibly.

1. Write a random join token as `site-<run>-join` in the platform Key Vault
   through Azure Resource Manager. It expires after one day. For `fidelity`,
   also write `site-<run>-sql` and `site-<run>-vpn` with that expiry. These
   secrets are created once for the run and retained on retries so SQL
   authentication and the VPN shared key remain stable across stack updates.
   The password has upper and lower case letters, a digit and a symbol. Create the network,
   identities and nodes with cluster configuration disabled.
   The node's first boot connects K3s to Azure Arc. The command waits up to 30
   minutes for the connected cluster to report `Connected`. In workload
   identity mode it then reads the cluster's OIDC issuer URL.
2. Update the stack with the OIDC issuer URL, creating the gateway's federated
   identity credential. Without a release version this is the final phase.
   With a version, the command obtains the signed platform and workload
   artefact summary from `cp_release_summary`, then:
   a. updates the stack with the shared cluster configuration and
      `releasesSuspended=true`, and waits up to 25 minutes for only the
      `platform` Flux configuration to report `Compliant`;
   b. updates the stack with `releasesSuspended=false`, then waits for every
      Flux configuration to report `Compliant`, using the remainder of the
      40-minute combined Flux wait budget after the platform wait. It gets at
      least 15 minutes.
   The platform source creates the namespaces and admission policies that
   constrain workloads. Keeping releases suspended until the platform is
   compliant prevents workload objects being applied without those controls.
   A source that keeps failing signature verification cannot recover without
   a new release, key or registry credential, so when an object of the
   platform configuration reports `VerificationError` for 10 minutes during
   the first wait, or any configuration reports it during the second wait,
   the wait ends early and the command fails. The two waits have a combined
   maximum of 40 minutes.

The Arc connection wait is limited to 30 minutes. The command has an
80-minute deployment deadline and prints each phase and its elapsed duration.
The platform Flux wait is limited to 25 minutes. The release Flux wait gets
the remainder of the combined 40-minute Flux wait budget, less time used by
the platform wait, and therefore always gets at least 15 minutes. After a
failure following stack creation, the failure report and cleanup have up to
30 additional minutes, leaving time within the workflow's 120-minute limit
for setup and posting the result.

The two stack updates and both Flux waits, when a release version is supplied,
are reported separately as `phase two (platform)`, `Flux platform`, `phase two
(releases)` and `Flux`. If a phase fails after stack creation, it reports the
phase, stack and connection states, each Flux configuration as Azure reports
it (compliance state, number
of reported objects, and the kind and Ready reason of each object that is not
compliant, without condition messages), the Azure Monitor extension as Azure
reports it (provisioning state, installed version, the names of its
configuration settings and the code and level of each status, without values or
messages) with the data collection rule associations of the cluster, and the
last content-free `first-boot:` lines from the node serial log. When the
cluster is connected, it runs one combined read-only diagnostic script on each
existing run-tagged site node, including worker pools, through Azure Run
Command. Each invocation is bounded by the smaller of 300 seconds and the
remaining reporting budget, without a separate fixed diagnostic deadline. It
reports:
the init containers and
containers of every namespace that are not ready or have restarted, repeated
lines once with their count, the pods that cannot be scheduled and the messages
of scheduling failures, the requests and limits allocated on the nodes, the
jobs that have not succeeded, and the reasons of the Warning events other than
those the Flux lines already show; the Flux sources, Helm releases and
kustomizations that are not ready, with their reasons and shortened Ready
messages, retaining safe `Kind/namespace/name` references, those that failed
for their own reason before those that wait for a dependency or a health check.
Each kustomization that is not ready is followed by its newest Warning event,
when present, with the reason and masked, shortened message so that the object
a health check waited for remains visible;
the workloads part, immediately after Flux, reports namespaces containing the
site's Flux kustomizations, except `flux-system`, and `cert-manager`:
certificates, certificate requests, issuers and cluster issuers whose Ready
condition is not True, with reasons and masked, shortened messages. Cluster
issuers are included regardless of namespace. For certificates it also reports
the Issuing reason, failed issuance attempts and last failure time; Deployments
and StatefulSets with lagging updated, ready or available replica counts or an
unobserved generation, with desired and actual counts, observed and current
generations and the Progressing reason; pods with waiting or unready init or
main containers, with container names, kinds and waiting reasons; storage claims
whose phase is not `Bound`, with the phase, storage class, that class's
`volumeBindingMode` and the Pod and CronJob consumers in the same namespace;
Jobs without a true `Complete` condition, with active and failed counts and the
reason of a true `Failed` condition; and Warning
events with the reasons `FailedMount`, `FailedCreate`, `FailedScheduling`,
`FailedAttachVolume` and `BackOff`, with counts and readable
`object Kind/namespace/name` references. Each
workloads report is limited to less than 4,096 bytes, with objects that are not
ready before events; for the Flux sources that failed signature verification,
the source-controller version, the format of each verification key, and, read
from the node with the site's pull credentials, whether the registry address
is private, whether a registry token is issued, whether the registry holds a
classic cosign signature for the verified digest and its payload can be
downloaded, and the Sigstore bundles among the referrers of the digest; the
last lines of the newest pod of each job that has not succeeded; the last error
lines of the other failing containers, those of the platform and application
namespaces first; and, for
the Container insights agent in any namespace, its daemon sets and deployments
with desired and ready counts, its pods, the status and revision of the
extension's Helm release, whether its configuration map exists, the Warning
event reasons of its objects, the last termination of each agent container with
its termination message, the messages of its failed probes (masked), the CPU
and memory use of the nodes and of the busiest pods, the newest revision and its
age of every Helm release of the cluster, the operating system and architecture labels of
the nodes and the state of the Arc agents that install and authenticate
extensions; and why agent processes stop: the kernel's out-of-memory messages,
the memory limits of the agent containers and the warning and error lines of
the agent's own log files inside its pods, masked and shortened.
Identifiers, addresses and tokens are masked, and keys and credentials are
never printed. It then attempts the same cleanup as `site-down`. The extension
operations of the shared cluster configuration can take more than the deadline
before Azure reports a failure.

`./deploy.sh site-diagnostics <run>` prints the same report for an existing run
without changing it, for example when a check leaves a Flux configuration
that does not recover.

When the Arc connection wait fails, `_site-node-boot.sh` runs read-only through
Run Command on each existing run-tagged site node, including worker pools,
before the failure report and normal cleanup. It reports cloud-init status,
the first failed boot stage name, k3s installation and service state, the node's
Ready condition, the Arc namespace and ready deployment count, and the recorded
boot exit status when available. For the registry, fixed Arc endpoints and the
Entra login hosts, it reports private, public or absent DNS resolution and
HTTPS response as yes, no or timeout within 10 seconds, without host values,
addresses or log content. Each call is bounded by the smaller of 300 seconds
and the remaining reporting budget; unavailable evidence is explicit. The same boot table is
available through `./deploy.sh site-diagnostics <run>` when Arc is absent or
disconnected, without changing the site.

At deployment, the site configures the platform and application namespaces
listed by the cloud stack. The `tier-a-tests` namespace remains in the
platform's container-log collection scope but is deliberately excluded from
the site's deployment-time Flux configurations, so a failed test cannot fail
`site-up`.

`/azure tier-a-test <run>` checks the site's successful stack and reads its
release source and signature verification settings from the existing Flux
configurations. It then updates the site stack with a unique test run ID and
`registryDataHost` as extra variables for `tier-a-tests` only. This keeps the
test release in the site's lifecycle while allowing the normal release
configuration to omit those test-only values. The command waits for the Job
and its summary logs in the platform workspace, then updates the stack to
remove the test configuration; the Job is pruned before the next test run.
The job also checks that `decision-service`, `tool-gateway` and
`connector-host` refuse calls without a token, with a token for another
audience, and with the test job's own service account for an operation outside
the permission matrix, as required by section 9.10.

`/azure tier-a-e2e <run>` first checks that the cloud-zone apps use the same
image references as the site's pinned release, then runs the Tier A checks
while retaining their namespace configuration for the end-to-end Job. It grants
the site identity access to only the three partner test secrets and removes
those role assignments immediately after submission. The runner waits up to
30 minutes for the proposal, five minutes for the hand-off, 20 minutes for
read-back and reconciliation, and 15 minutes for ledger verification; these
limits follow the pipeline in section 12.5 and the verification runner's
300-second active-job wait and 600-second verification wait. The command
removes the Job, test identities and namespace configuration on completion,
failure or signal. It reports only step outcomes, elapsed time and opaque
identifiers.

`/azure link-loss-check <run>` runs the Tier A checks, prepares the site test
helpers and signing keys, pauses intake and checks for an idle site before
submitting a partner test message. After confirming receipt, it narrows the
kill switch to the Service Bus private endpoint, denies connections and
restarts the boundary gateway container in place to close established
connections. This preserves the pod identity and avoids depending on a
replacement pod during the fault. It probes the endpoint, resumes intake and
checks that local work queues a message without delivery during the fault. It
then restores the rule, probes connectivity and
checks that delivery resumes without duplicates. Cleanup restores intake,
resolves any remaining test decision and removes the test resources. The
command has a 110-minute deadline and reports content-free results.

`/azure incident-drill <run>` records a synthetic near miss with the
use-case owner and severity, turns off the agent step, and places the case
under a legal hold. The use-case owner operates the decision switches, the
records manager sets and releases the hold, and an auditor reads the proposal
and audit records. At the tabletop, participants assess notification duties
and discuss root cause and correction. The command runs the evaluation gate
before restoring the agent step, then rejects the test decision and restores
the prior switches. The reference implementation has no incident store, so
the command output is the record of the tabletop; adopters keep real incidents
in their own incident process. Cleanup releases the hold, restores the
switches, removes the test jobs and keys, removes temporary role assignments
and restores the Tier A configuration. The command has a 100-minute deadline
and reports content-free results.

Tier A tests assume exclusive use: Azure operations run one at a time, each
site belongs to one run, and only test commands use the partner path.
The link-loss idle check is a sanity check scoped to the `sample` unit, which
contains the prepared record and Tier A cases. It does not prove exclusivity.

`./deploy.sh site-down <run>` does not redeploy the site stack. It removes
run-scoped role assignments and federated credentials while their identities
exist, directly deletes the run's Flux configurations and force-removes the
Flux extension through Azure Arc, then deletes the Arc-connected cluster and
the stack. It removes detached resources and run secrets, and verifies
remaining resources, role assignments and peerings across the site, platform
and cloud-zone resource groups. Any remaining item is listed by name and type
and makes the command fail. A failed deployment leaves the stack without
outputs, so `site-down` and `sweep` read the identity mode, OIDC issuer and
cluster-configuration state from the parameters of that deployment.

Before deletion, removal waits for any site stack operation in progress within
the command's available budget and prints the state it is waiting for. Terminal
states are `succeeded`, `failed` and `canceled`; an absent stack also ends the
wait. If the stack disappears, removal still deletes the connected cluster and
verifies that no resources tagged with the run ID remain. If the deadline
expires, removal fails and names the stack state. This wait also applies to the
automatic cleanup after a failed `site-up` and to the sweep.

`./deploy.sh sweep` removes runs whose `createdAt` tag is older than 24 hours, or
whose stack has remained in `deploying` for more than 130 minutes. It waits for
an active Resource Manager deployment before removing that run, and removes
orphaned `layer=site` Arc-connected clusters without a stack. `./deploy.sh
sweep <run>` targets one run, and `./deploy.sh sweep --all` selects every
`cp-site-*` stack. The site-up command performs the stale sweep before creating
a new run.

Removal deletes the run's join, SQL and VPN secrets after deleting the stack.
On a retry of an existing run, `site-up` retains its unexpired run secrets so
that they still match the running resources. If a required secret is missing or
expired, remove the run before creating it again.
When the run's stack succeeded and its last deployment applied the cluster
configuration, phase one keeps that configuration with the deployed release, so
that an update to a new release does not delete the extensions, the Flux
configurations and with them the workloads before phase two applies the new
release.

`./deploy.sh cancel-check <version>` proves the cancellation cleanup required by
section 15.7. It starts a new deployment and waits for a deploying site stack
and a run-tagged resource, then kills the entire child process group with
`SIGKILL`, without running its exit trap. Use
`./deploy.sh cancel-check <version> after-arc` to interrupt after Arc connects
and the cluster configuration deployment starts. The wait tracks progress;
`CP_MAX_MINUTES` optionally sets a caller deadline.
The deployment log is temporary and is not printed. The command reports the
deployment duration, sweeps only that run regardless of age or state, waits
for Resource Manager to finish deploying before removal, and verifies that
the stack, connected cluster and all run-tagged resources are gone. Its step
table fails if anything remains. Failure or a signal also triggers cleanup.

`./deploy.sh tier-a-run <version>` creates a new run, sweeps abandoned Tier A
runs, then runs `site-up`, `tier-a-test` and `site-down` in one job, printing
each command's output in a section and a final `Step | Result | Minutes` table.
The run ID is shown unmasked for resuming or removing the run. Tests run only
after a successful deployment. Teardown runs after success, failure or a signal.
The deployment step sets `CP_SITE_REMOVE_ON_FAILURE=false`, so a failed
deployment prints its failure report but leaves removal to the run's
`site-down` step, using the reserved teardown time rather than removing the
run twice. A standalone `site-up` keeps automatic removal enabled by default.
The overall deadline is 110 minutes, including a reserved 25 minutes for
teardown, within the workflow's 120-minute job limit. The deployment gets up
to 70 minutes, the upper end of the duration of a new site in the
[test session](../../README.md#test-session), which leaves about 15 minutes for
the Tier A test; after a shorter deployment the test gets up to 30 minutes.
The deployment waits reserve five minutes of the step limit for the failure
report, including the failed phase, Flux states and node diagnostics. If the
wait budget is exhausted, the deployment fails and reports before teardown.
An Azure call or stack deployment that runs beyond the step limit can still
interrupt the report. A site that needs longer is deployed and tested with the
separate commands.

A real job cancellation can kill the runner before its cleanup finishes.
After such a cancellation, `./deploy.sh sweep` or the stale-run sweep of the
next deploying command removes the remains when eligible under the age limits
above; `./deploy.sh sweep --all` selects them immediately. Operators can run
`sweep` and `status` at the end of each test session; there is no scheduled
sweep. Run IDs are unmasked for `tier-a-run`; `cancel-check` and other
identifiers remain sanitised.
Offline tests substitute child scripts with `CP_COMMAND_DIR` and set
`CP_WAIT_INTERVAL=0` to avoid polling delays.

`./deploy.sh site-whatif lean`, `./deploy.sh site-whatif gpu` and `./deploy.sh site-whatif fidelity` compile their respective
site parameters for the placeholder run `r000000` and report counts by resource
type and change type. They do not write a join secret or deploy resources. A
failed preview reports the outer and inner error codes of the what-if, never its
messages. The persistent platform and cloud-zone stacks must already have
outputs. A what-if runs the preflight validation of Azure, which refuses a VM
size without quota or one that a policy of the subscription disallows: when the
`gpu` preview fails with `QuotaExceeded` or `RequestDisallowedByPolicy`, it says
so and previews the GPU agent again with the general-purpose stand-in size
`Standard_D4s_v6`. When that preview passes, the refusal concerned the GPU size
and the rest of the profile is valid; `gpu.bicepparam` keeps the GPU size. In
this environment `fidelity` is built and previewed only, not deployed. When both
platform edge outputs are empty, its preview announces stand-ins: the gateway
ID uses `vpngw-<namePrefix>-fidelity-<suffix>` in the platform resource group,
and the proxy is `http://10.40.2.4:8080`, the first usable address of the
firewall subnet in the platform fidelity parameters. When the edge is present,
the preview uses its actual `vpnGatewayId` and `explicitProxyUrl` outputs.
The fidelity what-if uses random literal credentials and does not write secrets.

## Fidelity SQL Server

The fidelity site runs SQL Server 2025 on a Windows Server 2025 VM, using the
developer edition matching production: Enterprise Developer by default, or
Standard Developer by selecting the `stddev-gen2` image SKU. The production
operating system is not named by the design; Windows Server 2025 is the
reference image. The VM uses Trusted Launch, secure boot, vTPM, a Premium SSD
operating system disk, and separate Premium SSD data and log disks. Its
private address is in `snet-sql`, which accepts TCP 1433 only from the node
subnet. The SQL IaaS Agent registers the VM as PAYG and configures its data and
log files on those disks.

The SQL administrator password is a secret of the run and is read by the
bootstrap identity into the `local-data/sql-admin` secret as login `cpadmin`.
The same secret is resolved by ARM Key Vault parameter references for every
deployment of the fidelity stack. The VPN key follows the same lifecycle,
replacing the generated key that would otherwise change on every deployment.
The site identity can read only its own SQL secret. The platform vault enables
template deployment only for the fidelity profile, and its stack protection
allows the ARM deployment action needed to resolve those parameters.

This environment builds, lints and previews fidelity with what-if only; it
does not deploy the profile. A deployment also requires a SQL Server TLS
certificate trusted by the units, provided as the `sql-tls` secret in
`local-data`, as for Azure Local. Because `snet-sql` has no default outbound
access, the SQL Server VM also needs outbound access through the platform
firewall for Windows activation, updates and the SQL IaaS Agent extension.

## Identities and permissions

| Identity | Permission | Scope |
| --- | --- | --- |
| `id-cp-site-<run>` | Kubernetes Cluster - Azure Arc Onboarding | Site resource group |
| `id-cp-site-<run>` | Key Vault Secrets User | `registry-pull-password` secret in the platform Key Vault |
| `id-cp-site-<run>` | Key Vault Secrets User | `site-<run>-join` secret in the platform Key Vault |
| `id-cp-site-<run>` in fidelity | Key Vault Secrets User | `site-<run>-sql` secret in the platform Key Vault |
| `id-cp-site-<run>` in certificate mode | Key Vault Secrets User | `exchange-certificate` secret in the platform Key Vault |
| `id-cp-gateway-<run>` in workload identity mode, or the supplied gateway application in certificate mode | Azure Service Bus Data Sender for each `l2c-` queue | Individual Service Bus queue |
| Same gateway identity | Azure Service Bus Data Receiver for each `c2l-` queue | Individual Service Bus queue |
| `id-cp-gateway-<run>` in workload identity mode | Federated identity for `system:serviceaccount:boundary-gateway:boundary-gateway`, audience `api://AzureADTokenExchange` | Gateway user-assigned identity, only after an issuer URL is supplied |
| `id-cp-telemetry-<run>` in workload identity mode | Monitoring Metrics Publisher | Platform data collection rule only |
| `id-cp-telemetry-<run>` in workload identity mode | Federated identity for `system:serviceaccount:telemetry-collector:telemetry-collector`, audience `api://AzureADTokenExchange` | Telemetry user-assigned identity, only after an issuer URL is supplied |

The VM has only the bootstrap identity. Pods cannot use it: first boot must
block the instance metadata endpoint. The node accepts SSH key authentication
only, has no public IP, and uses the public key in `node-lock.pub`. Its private
part was discarded; the key does not provide an operator login path. Key Vault
and Service Bus assignments never apply to the vault or namespace.

In workload identity mode, the `telemetry-collector` release receives
`SITE_TELEMETRY_CLIENT_ID`, `SITE_TELEMETRY_TENANT_ID`,
`SITE_TELEMETRY_LOGS_ENDPOINT`, `SITE_TELEMETRY_TRACES_ENDPOINT` and
`SITE_TELEMETRY_METRICS_ENDPOINT`. Certificate identity mode has no
credential for Azure Monitor, so a site in that mode has no collector release,
no telemetry identity and no role assignment. The units' export attempts fail
and are dropped; telemetry export is available only in workload identity
mode.

## Cloud site contract

The stack supplies the imported `siteContract` to the shared cluster module.
The `lean` node carries both the system and application labels. The `gpu`
parameter file adds one GPU agent; it is for what-if only in this environment.
The fidelity file adds two app agents to the server.
The model clients project tokens with audience `foundry-local`, the same
audience used by Foundry Local and every model-serving profile.

| Contract item | Cloud site value | Source |
| --- | --- | --- |
| `clusterResourceId` | `arc-cp-<run>` in the site resource group | Site run and resource group |
| `nodePoolLabels.system` | `critical-path/system=true` | Lean node |
| `nodePoolLabels.app` | `critical-path/app=true` | Lean node |
| `nodePoolLabels.gpu` | `critical-path/gpu=true` | GPU agent pool |
| `storageClass` | `local-path` | K3s local storage |
| `gatewayClass` | `istio` | Cloud overlay Gateway API implementation |
| `loadBalancerClass` | Empty | K3s service load balancer |
| `sqlEndpoint` | Lean and GPU: `sql.local-data.svc.cluster.local,1433`; fidelity: SQL VM private address and port 1433 | Cloud overlay SQL service or fidelity SQL subnet |
| `sqlServerPrefix` | Lean and GPU: `nodeSubnetPrefix`; fidelity: `sqlSubnetPrefix` | Site subnet |
| `sqlAuthentication` | `sql-login` | Shared local-zone contract |
| `modelServingNamespace` | `model-serving` | Cloud model-serving namespace |
| `modelEndpoints.reasoning` | `https://model-reasoning.model-serving.svc.cluster.local:8443/v1` | Cloud model-serving overlay |
| `modelEndpoints.embedding` | `https://model-embedding.model-serving.svc.cluster.local:8443/v1` | Cloud model-serving overlay |
| `registry` | Platform registry login server | `registryLoginServer` output of `cp-platform` |
| `egress` | Lean and GPU: direct with empty proxy and proxy range. Fidelity: proxy mode with the platform explicit proxy, whose URL host must be IPv4 and supplies the proxy `/32` range. Both bypass K3s pod and service CIDRs, site CIDR, `.svc`, `.cluster.local`, private endpoint CIDR and SQL service name. Fidelity also bypasses the SQL VM address, registry login server and data host, Service Bus host, Key Vault host and `169.254.169.254` | K3s ranges, site parameters and platform outputs |
| `dnsServers` | Resolver inbound IP | `resolverInboundIp` output of `cp-platform` |
| `privateEndpointPrefix` | Platform private endpoint CIDR | `privateEndpointPrefix` output of `cp-platform` |
| `apiServerPrefix` | Node subnet CIDR | `nodeSubnetPrefix` parameter |
| `operatorNetworkPrefix` | Site address space | `addressSpace` parameter |
| `exchangeNamespace` | Service Bus namespace FQDN | `serviceBusHost` output of `cp-platform` |
| `identityMode` | `workload-identity` by default, or `certificate` | `CP_IDENTITY_MODE` |
| `gatewayTenantId` | Current Azure tenant in workload identity mode | `tenant().tenantId`, or supplied certificate tenant |
| `gatewayClientId` | Gateway managed identity client ID, or supplied application client ID | Site identity or certificate-mode parameters |

## Network and first boot

The `agentPools` parameter describes additional nodes by pool name, count,
size, Kubernetes labels and taints. Pool names are lower-case alphanumeric,
begin with a letter and have at most eight characters; each pool has zero to
five nodes. The `lean` parameter file has no agent pools. The `gpu` parameter
file has one agent, sized `Standard_NC24ads_A100_v4` and tainted
`nvidia.com/gpu=present:NoSchedule`. Fidelity requires exactly one `app` pool
of two to five agents, labelled `critical-path/app=true` and without taints.
The server retains both `critical-path/system=true` and `critical-path/app=true`.
The fidelity parameter file uses two `Standard_D4s_v6` app agents.

The GPU agent installs the production R580 server driver from Ubuntu:
`nvidia-utils-580-server`, `nvidia-compute-utils-580-server` and
`libnvidia-compute-580-server` are pinned to `580.173.02-0ubuntu0.24.04.1`.
It installs Canonical-signed `linux-modules-nvidia-580-server-$(uname -r)` for
the running Azure kernel, without DKMS, and refuses a module version other than
`580.173.02`. The pinned image and driver version must be updated together:
the kernel-specific package avoids a reboot into the archive's newest kernel,
and the version check stops a node without matching signed modules.

The NVIDIA Container Toolkit packages `nvidia-container-toolkit`,
`nvidia-container-toolkit-base`, `libnvidia-container-tools` and
`libnvidia-container1` are pinned to `1.20.2-1` from NVIDIA's repository. Its
primary signing key fingerprint is `C95B321B61E88C1809C4F759DDCAE044F796ECB0`.
The driver and runtime are installed before K3s starts. The cloud platform
source provides the NVIDIA runtime class and a device plugin on GPU nodes.
The `gpu` profile selects the CUDA reasoning overlay while keeping the same
model endpoint. The GPU model weights use a separate node-local claim; no GPU
machine is deployed in this environment.

The node subnet has no default outbound access. The subnet NSG permits traffic
within the site CIDR, denies inbound traffic from the internet and other
peered virtual networks. Lean and GPU send outbound traffic through the NAT gateway.
The outbound `kill-switch` rule has priority 100 and allows traffic to
`privateEndpointPrefix`. During `/azure link-loss-check <run>`, the command
narrows the rule to the Service Bus private endpoint IPv4 address and sets its
access to `Deny`, blocking new exchange connections without blocking other
private endpoints. It restores the original allow rule after the fault.
The server receives the fifth address of the node subnet as a static private
IP; agents use it to reach the K3s API and depend on the server deployment.

Fidelity has no NAT gateway or NAT public IP and has no default route to the
internet. Its `10.45.0.0/22` network contains the `10.45.0.0/24` node subnet
and `10.45.3.0/27` GatewaySubnet. The gateway subnet must be a canonical IPv4
range of /27 or larger, inside the site network and disjoint from the nodes.
The site and cloud-zone networks remain peered. Instead of platform peering,
two VNet-to-VNet VPN connections link the site and platform route-based
gateways. Both use IKEv2 and the same secure shared key; every deployment
sets a new key. Both connections are resources of the site stack; Azure defines
no join action for virtual network gateways, so the platform stack excludes no
gateway action from its deny assignment.

The explicit platform firewall proxy provides external egress for nodes and Arc
agents; cluster configuration receives the same proxy and bypass list for
workloads. First boot configures apt, the K3s service and Arc to use the proxy;
the metadata endpoint is always accessed without it. Arc gateway is not used.
The proxy egress policies permit the boundary gateway and model download job
to reach the proxy. Fidelity selects the external local-data provisioning
overlay; the database VM and run secrets are supplied separately.

The first-boot renderer receives only these settings as `SITE_*` environment
variables: `SITE_RUN`, `SITE_CLUSTER_NAME`, `SITE_RESOURCE_GROUP`,
`SITE_LOCATION`, `SITE_SUBSCRIPTION_ID`, `SITE_TENANT_ID`, `SITE_REGISTRY`,
`SITE_REGISTRY_TOKEN`, `SITE_KEY_VAULT_NAME`, `SITE_REGISTRY_SECRET`,
`SITE_IDENTITY_MODE`, `SITE_EXCHANGE_CERTIFICATE_SECRET`,
`SITE_NODE_LABELS`, `SITE_NODE_ROLE`, `SITE_SERVER_ADDRESS`, `SITE_NODE_SUBNET_PREFIX`,
`SITE_NODE_COUNT`, `SITE_NODE_POOL_LABELS`, `SITE_NODE_POOL_TAINTS`,
`SITE_JOIN_SECRET`, `SITE_EGRESS_PROXY`, `SITE_EGRESS_NO_PROXY`, `SITE_SQL_ENDPOINT`, `SITE_EXCHANGE_NAMESPACE`,
`SITE_PRIVATE_ENDPOINT_PREFIX`, `SITE_GATEWAY_CLIENT_ID` and
`SITE_GATEWAY_TENANT_ID`. The gateway IDs are empty in workload identity mode.
The registry token value is its Key Vault secret name, not a credential. The
rendered cloud-init document is passed as a secure Bicep parameter and is not
an output.

The renderer is deterministic for the same settings. Azure refuses to change
the custom data of an existing virtual machine, and the first-boot scripts may
change between two deployments of the same run. Every command that deploys the
site stack therefore lists the node machines of the run that already exist and
passes their names as `existingNodeNames`; the node module leaves the custom
data out for these machines, so they keep the document they were created with.
A change to first boot reaches only machines created afterwards, which in
practice means a new run.

Run `/azure site-isolation-check <run>` after the site stack succeeds. It checks
that peering with the cloud test network is connected before the probe job checks
every machine address on ports 22, 443, 6443 and 10250. The SQL private endpoint
is the reachable control. No site address is printed.

The test address space is `10.44.0.0/22`, with `10.44.0.0/24` for the node.
It does not overlap the platform (`10.40.0.0/22`), cloud zone
(`10.41.0.0/22`), K3s pod (`10.42.0.0/16`) or service (`10.43.0.0/16`)
ranges. Each profile has one fixed address slot and supports only one active
site run at a time. Preflight checks address overlap with the hub networks,
conflicting hub peerings and names already used by another run. There is no
address allocator; a rebuild beside a running site is not supported when both
would use the same profile slot. Remove the existing site before rebuilding.

## Bill of materials and cost

`infra/bom.yaml` pins the Azure Verified Modules used by this adapter and the
explicit Ubuntu Server 24.04 LTS marketplace image version, whose standard
support ends on 31 May 2029. The first `site-up` deployment confirms that this
image version is still published in the selected region. The indicative
cost of a `lean` run is about USD 0.5 per hour while it exists. This estimate
is regional and excludes the persistent platform and cloud-zone resources.

---

Reviewed and curated with the help of AI.
