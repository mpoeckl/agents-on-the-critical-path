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

Use the commands in this order:

1. `/azure platform-up`
2. `/azure mirror-images`, then `/azure registry-check`
3. `/azure build-release`
4. `/azure cloud-zone-up <release version>`, then `/azure cloud-smoke`
5. Run `/azure tier-a-run <version>` for the complete Tier A flow, or use
   `/azure site-up <run> [<release version>] [<profile>]`, followed by
   `/azure tier-a-test <run>`, `/azure release-signature-check <run>` and
   `/azure site-down <run>`.
6. `/azure cancel-check <version>`
7. `/azure status`, then `/azure sweep`
8. `/azure cloud-zone-down`
9. `/azure platform-down`
10. `/azure soft-deleted`, or `/azure soft-deleted purge` when the pipeline
    identity has the required subscription-level rights.

For an on-demand Tier B verification, deploy the host with
`/azure tier-b-up <run>`, wait for `/azure tier-b-status <run>` to report
`deployed`, then run `/azure tier-b-site-up <run> <release version>`. That
command stops after the platform Flux configuration is `Compliant`; the next
verification step provisions SQL and applies the workload release. Use
`/azure tier-b-site-down <run>` to remove only the nested site, or finish the
run with `/azure tier-b-down <run>` to remove the site and host.

See the [test environment](../docs/12-test-environment.md) and
[deployment and operations](../docs/13-deployment-and-operations.md) guidance
for the design and operating procedures. The [command table](../scripts/README.md)
describes each command and its Azure effects.

The `/azure soft-deleted` command lists matching deleted Key Vaults, Azure AI
services accounts and API Management services in the test environment's
location. Purging requires subscription-scope rights:
`Microsoft.KeyVault/locations/deletedVaults/purge/action`,
`Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete`
and `Microsoft.ApiManagement/locations/deletedservices/delete`. The subscription
owner must either grant these actions to the pipeline identity for final
cleanup, or purge the listed resources directly with `az keyvault purge`,
`az cognitiveservices account purge` and `az apim deletedservice purge`.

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
