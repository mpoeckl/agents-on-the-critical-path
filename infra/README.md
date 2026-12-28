# Infrastructure

The infrastructure deploys the platform, cloud zone and local-zone sites from
code. The test environment places every deployed layer in the one resource group
named by the repository variable `AZURE_RESOURCE_GROUP`. The platform, cloud
zone and each site run have their own deployment stack, with deny settings
protecting the resources each stack manages.

| Layer | Responsibility | Guidance |
| --- | --- | --- |
| [`platform/`](platform/README.md) | Shared Service Bus, private registry, build machine, Key Vault, private DNS and resolver, and optional firewall and VPN | [Test environment, section 12.5](../docs/12-test-environment.md#125-tier-a-design) |
| [`cloud-zone/`](cloud-zone/README.md) | Container Apps, Azure SQL, model services, Application Gateway and API Management for the partner path, archive storage, and the network connections for the cloud zone | [Cloud zone](../docs/08-azure-architecture.md#83-cloud-zone) |
| [`local-zone/`](local-zone/README.md) | Shared cluster configuration and the contract produced by every site adapter | [Site adapters](../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone) |
| [`sites/cloud/`](sites/cloud/README.md) | Tier A site adapter: K3s on Azure virtual machines connected to Azure Arc | [Test environment, section 12.5](../docs/12-test-environment.md#125-tier-a-design) |
| [`sites/azure-local/`](sites/azure-local/README.md) | Site adapter for AKS on Azure Local, logical networks and virtual machines | [Azure Local](../docs/08-azure-architecture.md#84-local-zone-on-azure-local) |
| [`tier-b/`](tier-b/README.md) | Nested Azure Local host for the on-demand Tier B verification environment | [Test environment, section 12.4](../docs/12-test-environment.md#124-recommended-strategy-test-tiers) |

The site adapter profiles are `lean`, `gpu` and `fidelity`. This test environment
deploys `lean` for Tier A. It builds, lints and previews `gpu` and `fidelity` with
what-if only. When the subscription refuses the GPU size, by quota or by policy,
the `gpu` preview uses a general-purpose stand-in size for the GPU agent, as the
[cloud site adapter README](sites/cloud/README.md) describes. A fidelity
deployment also needs the items listed in the
[cloud site adapter README](sites/cloud/README.md#fidelity-sql-server).

## Test session

The [getting started guide](../docs/16-getting-started.md) describes the path
from an empty subscription. The subscription owner prepares the subscription
once, as described in
[preparing a test subscription](../docs/12-test-environment.md#129-preparing-a-test-subscription).
Then use the commands in this order:

1. `/azure setup-check`, which confirms the setup and the quotas from the
   pipeline without changing anything
2. `/azure platform-up`
3. `/azure mirror-images`, then `/azure registry-check`
4. `/azure build-release`
5. `/azure cloud-zone-up <release version>`, then `/azure cloud-smoke`
6. `/azure site-up <run> <release version> [<profile>]`
7. The Tier A checks on the site: `/azure tier-a-test <run>`,
   `/azure site-isolation-check <run>`, `/azure exchange-public-check`,
   `/azure release-signature-check <run>`, `/azure release-admission-check <run>`,
   `/azure tier-a-e2e <run>`, `/azure telemetry-canary-check <run>`,
   `/azure link-loss-check <run>`, `/azure incident-drill <run>` and
   `/azure extension-versions --site <run>`
8. `/azure site-down <run>`
9. `/azure cancel-check <version>`
10. `/azure status`, then `/azure sweep`
11. `/azure cloud-zone-down`
12. `/azure platform-down`
13. `/azure soft-deleted`, or `/azure soft-deleted purge` when the pipeline
    identity has the required subscription-level rights.

`/azure tier-a-run <version>` replaces steps 6 to 8 when only the Tier A test
job is needed: it deploys a site, runs the job and removes the site in one job.

The site and the cloud zone run the same release. The flow checks
`/azure tier-a-e2e`, `/azure link-loss-check` and `/azure incident-drill` refuse
to start when the images of the cloud workers differ from the site's release, so
a release that changes service code is deployed with `/azure cloud-zone-up` as
well as `/azure site-up`. A release that changes only the test job image needs
only `/azure site-up`, and the node tools of the commands come from the
repository without a release.

In the reference implementation's test subscription, a new platform took about
9 minutes, `/azure mirror-images` into a new registry about 20 minutes and
`/azure build-release` about 10 minutes. A new cloud zone, which creates API
Management, took about 52 minutes and an update of it about 23 minutes; a new
site took about 30 minutes and an update of an existing site about 20 minutes.
`/azure tier-a-e2e` and `/azure incident-drill` took about 30 to 35 minutes
each, `/azure link-loss-check` about 50 minutes, including its fault of five
minutes, and `/azure telemetry-canary-check` about 10 minutes. The
[command table](../scripts/README.md#azure-operations-command-table) lists the
deadline of every command. A site whose node was stopped, for example by
subscription automation, is removed with `/azure site-down <run>` and deployed
again under a new run ID.

The workflow posts a result for every command, also when the command fails.
When no result appears within the job limit of 120 minutes, the run was lost,
for example during an incident of GitHub Actions, and the command is posted
again: the flow checks first close the open test cases of earlier runs, and
their test credentials replace any that a lost run left behind.

When a command fails, read-only commands locate the cause without changing
Azure. `/azure status` lists the stacks, runs, machines and leftovers of the
test environment. `/azure site-diagnostics <run>` reports a site's stack, its
Arc connection, every Flux configuration, the monitoring extension and the
node. `/azure site-flow-state <run>` prints the inbox, the decision log records
and the cases of the site's database and the events of the decision service,
and `/azure flow-diagnostics <minutes>` the exchange queues and the spans and
log events of the units; both show types, states, counts and times, never
message content. `/azure cloud-events <app or job>` and
`/azure cloud-provision-logs` cover the cloud workers, and
`/azure partner-path-logs` the partner path.

For an on-demand Tier B verification, deploy the host with
`/azure tier-b-up <run>` and wait until `/azure tier-b-status <run>` reports
`deployed`; the nested build takes several hours. Then run
`/azure tier-b-site-up <run> <release version>`, which deploys the Azure Local
site, configures its SQL Server and succeeds when every Flux configuration is
`Compliant`, and `/azure tier-b-e2e <run>` for the hello-world flow. Use
`/azure tier-b-site-down <run>` to remove only the nested site, or finish the
run with `/azure tier-b-down <run>` to remove the site and host.

For the recorded acceptance, Tier B run `r13b0a1` updated to release `7bcbe12-845` on 13 December 2026 using automatic site-up continuation.

End-to-end run `te1b10a` passed all 27 Tier A checks on 14 December.

The ingress fix preserves the client address with `externalTrafficPolicy: Local`; the pod-network probe is informational and the operator-node probe determines the ingress verdict.

The policy probe fix makes the Gatekeeper denial observable: policy extension `1.21.0` admitted the probe without the temporary constraint and `K8sAzureV2ContainerAllowedImages` denied it with the constraint; the assignment was removed. The site stack omits the extension by default.

Delivery of Kubernetes audit writes passed on 11 December: 39 records reached the case-sensitive table `ArcK8sAuditAdmin`. The corrected read on 14 December confirmed that the connected cluster's `kubernetes-audit` setting enabled `kube-audit-admin` for the platform workspace. The preceding 24 hours had 545 records in `ArcK8sAuditAdmin`, latest at 08:40 UTC; `ArcK8sAudit` and `ArcK8sControlPlane` were empty and `AzureDiagnostics` was absent. The setting response did not report a destination type; the resource-specific table evidence is consistent with the site's `Dedicated` destination.

For Tier B, continuation resumes the run and skips completed stages. If continuation starts automatically, wait for the workflow result. If the command prints a manual continuation command instead, post it only after checking `/azure tier-b-status <run>` and only when the reported state and printed reason allow it. Do not retry blindly.

The nightly stop applies to regular VMs, not the Tier B host or nested Azure Local site. If the external stop schedule stops a Tier A node, remove that stopped site and deploy it again under a new run ID. Every Tier B run still ends with `/azure tier-b-down`.

See the [test environment](../docs/12-test-environment.md) and
[deployment and operations](../docs/13-deployment-and-operations.md) guidance
for the design and operating procedures. The [command table](../scripts/README.md)
describes each command and its Azure effects.

The `/azure soft-deleted` command lists matching deleted Key Vaults, Azure AI
services accounts, API Management services and Log Analytics workspaces in the
test environment's location. Workspaces are listed for review and are not purged
by this command. Purging Key Vaults, Azure AI services accounts and API
Management services requires subscription-scope rights:
`Microsoft.KeyVault/locations/deletedVaults/purge/action`,
`Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete`
and `Microsoft.ApiManagement/locations/deletedservices/delete`. During
subscription bootstrap, `--subscription-purge-role` optionally creates and
assigns a custom role containing only these actions to the pipeline identity.
Without that option, the subscription owner can purge the listed resources
directly with `az keyvault purge`, `az cognitiveservices account purge` and
`az apim deletedservice purge`.

The platform stack declares the Application Insights Failure Anomalies rule
without an action group and removes it with the stack. Azure can still create
the `Application Insights Smart Detection` action group for a new component;
`/azure platform-down` deletes it unless another alert rule in the subscription
refers to it or its references cannot be verified. A resource group without
other resources is then removed with
`bootstrap-test-subscription.sh --remove --yes` without `--force`.

## Bill of materials and capabilities

[`bom.yaml`](bom.yaml) records the platform components, versions, sources,
support ends, owners and validation tiers. Do not update `validatedIn` until
acceptance evidence is available. The [bill of materials tests](../tests/infra/test_bom.py)
check its entries and pinned image digests.

[`capabilities.yaml`](capabilities.yaml) records site capabilities. Its test
checks that shared manifests use only capabilities available on both supported
site types. Run `bash scripts/check-infra.sh` to build and lint the
infrastructure and run the infrastructure tests.

---

Reviewed and curated with the help of AI.
