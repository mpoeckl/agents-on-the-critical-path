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
from an empty resource group. The subscription owner prepares the subscription
once, as described in
[preparing a test subscription](../docs/12-test-environment.md#129-preparing-a-test-subscription).
Then the main path is:

1. `./deploy.sh up [--tier-b]` deploys the platform, release and test sites.
2. `./deploy.sh verify <run> [--tier-b]` runs the documented verification checks.
3. `./deploy.sh down --all` removes the runs and all deployed stacks.

The individual operations are also available and can be used instead of the
composite path:

1. `./deploy.sh setup-check`, which confirms the setup and the quotas without changing anything
2. `./deploy.sh platform-up`
3. `./deploy.sh mirror-images`, then `./deploy.sh registry-check`
4. `./deploy.sh build-release`
5. `./deploy.sh cloud-zone-up <release version>`, then `./deploy.sh cloud-smoke`
6. `./deploy.sh site-up <run> <release version> [<profile>]`
7. The Tier A checks on the site: `./deploy.sh tier-a-test <run>`,
   `./deploy.sh site-isolation-check <run>`, `./deploy.sh exchange-public-check`,
   `./deploy.sh release-signature-check <run>`, `./deploy.sh release-admission-check <run>`,
   `./deploy.sh tier-a-e2e <run>`, `./deploy.sh telemetry-canary-check <run>`,
   `./deploy.sh link-loss-check <run>`, `./deploy.sh incident-drill <run>` and
   `./deploy.sh extension-versions --site <run>`
8. `./deploy.sh site-down <run>`
9. `./deploy.sh cancel-check <version>`
10. `./deploy.sh status`, then `./deploy.sh sweep`
11. `./deploy.sh cloud-zone-down`
12. `./deploy.sh platform-down`
13. `./deploy.sh soft-deleted`, or `./deploy.sh soft-deleted purge` when the deployment identity has the required subscription-level rights.

`./deploy.sh tier-a-run <version>` replaces steps 6 to 8 when only the Tier A test
job is needed: it deploys a site, runs the job and removes the site in one operation.

The site and the cloud zone run the same release. The flow checks
`./deploy.sh tier-a-e2e`, `./deploy.sh link-loss-check` and `./deploy.sh incident-drill` refuse
to start when the images of the cloud workers differ from the site's release, so
a release that changes service code is deployed with `./deploy.sh cloud-zone-up` as
well as `./deploy.sh site-up`. A release that changes only the test job image needs
only `./deploy.sh site-up`, and the node tools of the commands come from the
repository without a release.

The [command table](../scripts/README.md#azure-operations-command-table) lists the
deadline of every command. A site whose node was stopped, for example by
subscription automation, is removed with `./deploy.sh site-down <run>` and deployed
again under a new run name.

When a command fails, read-only commands locate the cause without changing
Azure. `./deploy.sh status` lists the stacks, runs, machines and leftovers of the
test environment. `./deploy.sh site-diagnostics <run>` reports a site's stack, its
Arc connection, every Flux configuration, the monitoring extension and the
node. `./deploy.sh site-flow-state <run>` prints the inbox, the decision log records
and the cases of the site's database and the events of the decision service,
and `./deploy.sh flow-diagnostics <minutes>` the exchange queues and the spans and
log events of the units; both show types, states, counts and times, never
message content. `./deploy.sh cloud-events <app or job>` and
`./deploy.sh cloud-provision-logs` cover the cloud workers, and
`./deploy.sh partner-path-logs` the partner path.

For an on-demand Tier B verification, deploy the host with
`./deploy.sh tier-b-up <run>` and wait until `./deploy.sh tier-b-status <run>` reports
`deployed`; the nested build takes several hours. Then run
`./deploy.sh tier-b-site-up <run> <release version>`, which deploys the Azure Local
site, configures its SQL Server and succeeds when every Flux configuration is
`Compliant`, and `./deploy.sh tier-b-e2e <run>` for the hello-world flow. Use
`./deploy.sh tier-b-site-down <run>` to remove only the nested site, or finish the
run with `./deploy.sh tier-b-down <run>` to remove the site and host.

The ingress preserves the client address with `externalTrafficPolicy: Local`; the pod-network probe is informational and the operator-node probe determines the ingress verdict.

The policy check tests Gatekeeper admission with a temporary assignment, which it removes afterwards. The site stack omits the extension by default. The audit diagnostic checks delivery to the resource-specific `ArcK8sAuditAdmin` table and the cluster's diagnostic setting.

For Tier B, continuation resumes the run and skips completed stages. If the command prints a manual continuation command, check `./deploy.sh tier-b-status <run>` and continue only when the reported state and printed reason allow it.

Some subscriptions schedule regular virtual machines, including the build machine and Tier A site nodes, to be deallocated. If a Tier A node is stopped, remove that site and deploy it again.

See the [test environment](../docs/12-test-environment.md) and
[deployment and operations](../docs/13-deployment-and-operations.md) guidance
for the design and operating procedures. The [command table](../scripts/README.md)
describes each command and its Azure effects.

The `./deploy.sh soft-deleted` command lists matching deleted Key Vaults, Azure AI
services accounts, API Management services and Log Analytics workspaces in the
test environment's location. Workspaces are listed for review and are not purged
by this command. Purging Key Vaults, Azure AI services accounts and API
Management services requires subscription-scope rights:
`Microsoft.KeyVault/locations/deletedVaults/purge/action`,
`Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete`
and `Microsoft.ApiManagement/locations/deletedservices/delete`. During
subscription bootstrap, `--subscription-purge-role` optionally creates and
assigns a custom role containing only these actions to the deployment identity.
Without that option, the subscription owner can purge the listed resources
directly with `az keyvault purge`, `az cognitiveservices account purge` and
`az apim deletedservice purge`.

The platform stack declares the Application Insights Failure Anomalies rule
without an action group and removes it with the stack. Azure can still create
the `Application Insights Smart Detection` action group for a new component;
`./deploy.sh platform-down` deletes it unless another alert rule in the subscription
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
