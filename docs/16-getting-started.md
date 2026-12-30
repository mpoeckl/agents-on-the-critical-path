# 16. Getting started

This guide describes a path from an empty resource group to a running deployment of the reference implementation, its verification and removal. Use `./deploy.sh` and its [command table](../scripts/README.md#azure-operations-command-table).

The deployment is a test environment. Its cloud zone runs in an Azure region, and its local zone runs as a Tier A site on Azure virtual machines with K3s, connected to Azure Arc ([section 12.5](12-test-environment.md#125-tier-a-design)). An optional Tier B run adds a nested Azure Local instance ([section 12.4](12-test-environment.md#124-recommended-strategy-test-tiers)). Everything lives in one resource group of one subscription. The [known limitations](15-implementation-plan.md#known-limitations) list what the deployment does not test.

## 16.1 Prerequisites

| Prerequisite | Detail |
| --- | --- |
| Subscription | A dedicated subscription. The person who runs the setup holds Owner, or Contributor together with User Access Administrator or Role Based Access Control Administrator, without conditions |
| Directory | The same person can read the service principals of the directory. External guest accounts often cannot |
| Quota | In the region of the test environment (`swedencentral` by default): 20 vCPUs of the Dsv6 family, 32 vCPUs of the Esv6 family for Tier B only, 52 regional vCPUs in total, and 10 capacity units of `gpt-5.4-mini` with the `DataZoneStandard` deployment type. The setup reports the free quota and what to request; it never requests quota. The sizes come from the test parameter files ([section 12.9](12-test-environment.md#requirements)) |
| Subscription policy | No automation that disables shared key access or public network access of storage accounts. Some subscriptions schedule regular virtual machines to stop; redeploy a Tier A site if its node is stopped ([section 12.8](12-test-environment.md#128-risks-and-limits)) |
| Tools | Azure CLI, Git, `jq`, Python 3 and Bash 4 or later, in Azure Cloud Shell (Bash), Linux or WSL. Optional federation also needs `curl` and, unless using `--skip-github`, the GitHub CLI signed in with administration rights on the repository |
| Repository | A clean Git checkout whose HTTPS origin is accessible to the operator and the build machine and contains the selected commit. A GitHub account or workflow is not required |

GPU sizes are parameters of the site adapters. The test parameter files use general-purpose sizes, so no GPU quota is needed.

## 16.2 Prepare the subscription

The subscription owner runs the setup once from the root of the clone:

```bash
az login --tenant <tenant-id>    # not needed in Cloud Shell
az account set --subscription <subscription-id>
cp deploy.env.example deploy.env
# Edit deploy.env for the target subscription, location and resource group.
./deploy.sh prepare
./deploy.sh check
```

Federation is not enabled by `prepare`. To opt in, sign in with `gh auth login` or use `--skip-github`, then run `./deploy.sh github-federation --repo <owner>/<repository>` with the same subscription, resource group and location options. Review and confirm both displayed subjects. For non-interactive use, review the subjects first and pass `--confirm-subjects`, or use the global `--yes` option.

The preparation and optional federation setup create or check the following items:

| Item | Content |
| --- | --- |
| Resource providers | Registration of the providers that the deployments use; the setup waits for progress until all are registered |
| Resource group | The configured group and location, with tags for the project, the purpose and the object IDs of the Azure Local and Kubernetes runtime service principals when available |
| Identity | Optional user-assigned managed identity `id-critical-path-github` by default; `./deploy.sh github-federation --identity-name <name>` selects another name, recorded in the resource group tag `cpPipelineIdentityName` |
| Federated credentials | Optional federation creates two credentials for the `main` branch, one by names and one by immutable owner and repository IDs |
| Role assignments | Optional federation grants Contributor and a constrained Role Based Access Control Administrator on the resource group, and Reader on the subscription |
| Repository variables | Optional federation sets `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP` and `AZURE_LOCATION` |

A second run changes nothing when the setup is correct:

| Mode | Effect |
| --- | --- |
| `./deploy.sh prepare` | Prepares the resource group without GitHub federation |
| `./deploy.sh check` | Checks preparation and capabilities without changes. Existing federation credentials are reported as unverified, without contacting GitHub |
| `./deploy.sh github-federation --repo <owner>/<repository> --check` | Checks the identity, expected credentials and the entire credential inventory against the explicit repository; unexpected credentials are gaps |
| `./deploy.sh github-federation --repo <owner>/<repository> --skip-github` | Prints the five repository variables instead of setting them |

Request any missing quota in the Azure portal before deployment. `--repo` is required for federation and has no default.

### Configuration

The configuration file contains unquoted `KEY=value` lines. Environment variables override file values; command-line options override both. The file is not executed as a shell script. `--config <path>` selects another file.

| Variable | Required | Default and purpose |
| --- | --- | --- |
| `AZURE_SUBSCRIPTION_ID` | Yes | Target subscription ID; must match the signed-in Azure CLI subscription |
| `AZURE_LOCATION` | Yes | Azure region of the resource group |
| `AZURE_RESOURCE_GROUP` | Yes | Resource group for every layer |
| `TIER_B_INSTANCE_REGION` | No | `westeurope`; Azure Local instance registration region |
| `TIER_B_VM_SIZE` | No | `Standard_E32s_v6`; Tier B host size |
| `CP_DEPLOYER_OBJECT_ID` | No | Detected signed-in principal; override when principal detection is not possible |
| `CP_STALL_SECONDS` | No | `1200`; default progress timeout in seconds |
| `CP_IMAGE_STALL_SECONDS` | No | `1800`; image import progress timeout |
| `CP_VM_RUN_COMMAND_STALL_SECONDS` | No | `1200`; VM run command progress timeout |
| `CP_NOTIFICATION_STALL_SECONDS` | No | `300`; notification progress timeout |
| `CP_PROVISIONING_STALL_SECONDS` | No | `900`; provisioning progress timeout |
| `CP_RELEASE_VERSION` | No | Derived from the source commit and current time; set a stable value before deployment if the same release must be resumed |

For authenticated Docker Hub imports, set both `CP_DOCKERHUB_USERNAME` and `CP_DOCKERHUB_TOKEN` in the operator shell, not in the file. Leave both unset for anonymous imports.

## 16.3 Deploy

From the repository root, run `./deploy.sh up` to deploy all Tier A layers. Add `--tier-b` to include the nested Azure Local site. Record the run ID printed by the command for verification. The command performs the following stages in order; durations are indicative measurements, not deadlines.

| Step | Command | Result | Duration in the reference test subscription |
| --- | --- | --- | --- |
| 1 | `./deploy.sh setup-check` | Checks preparation and quotas without changes | Deadline 10 minutes |
| 2 | `./deploy.sh platform-up` | Shared platform: Service Bus, private registry, build machine, Key Vault, private DNS and resolver | About 9 minutes for a new platform |
| 3 | `./deploy.sh mirror-images`, then `./deploy.sh registry-check` | Imports the pinned site images and charts into the private registry and checks that only the build machine reaches it | About 20 minutes |
| 4 | `./deploy.sh build-release` | Builds and publishes a signed release on the build machine; the result names the release version | About 10 minutes |
| 5 | `./deploy.sh cloud-zone-up <version>`, then `./deploy.sh cloud-smoke` | Cloud zone and a smoke test of its model endpoints | About 52 minutes for a new cloud zone; about 23 minutes for an update |
| 6 | `./deploy.sh site-up <run> <version>` | A Tier A site under the run ID `<run>`; an optional third argument selects the profile (`lean`, `gpu` or `fidelity`; the test deploys `lean`) | About 30 minutes for a new site; about 20 minutes for an update |

For authenticated Docker Hub imports in step 3, set both `CP_DOCKERHUB_USERNAME` and
`CP_DOCKERHUB_TOKEN` to non-empty values in the operator shell. Obtain the token securely without
putting it in commands or shell history. The credentials apply only to `docker.io`. Leave both
variables unset for anonymous imports; a partial or empty pair is rejected before Azure is contacted.

While site stacks exist, `./deploy.sh platform-up` refuses an update because it can reset their
registry pull password. `./deploy.sh platform-up --force` overrides the guard and can interrupt
image pulls.

`./deploy.sh tier-a-run <version>` replaces step 6 and the Tier A verification: it deploys a site, runs the Tier A test job and removes the site (deadline 110 minutes).

The release version is optional for `./deploy.sh cloud-zone-up` and `./deploy.sh site-up`. On an existing cloud zone with apps, `./deploy.sh cloud-zone-up` without a version refuses; use `./deploy.sh cloud-zone-up <version>` to update them, or `./deploy.sh cloud-zone-up --remove-apps` to remove them explicitly. During a versioned update, existing app images remain in place until provisioning succeeds. This guide passes the version explicitly so that the cloud zone and the site run the same signed release. A release that changes service code is deployed with both commands; the flow checks refuse to start when the images of the cloud workers differ from the release of the site ([infrastructure guide](../infra/README.md#test-session)).

### Optional Tier B

Tier B deploys a nested Azure Local instance and an Azure Local site. It needs the Esv6 quota.

| Step | Command | Result |
| --- | --- | --- |
| 1 | `./deploy.sh tier-b-up <run> [<instance region>] [--force]` | Creates the nested Azure Local host. The instance registers in `westeurope` by default |
| 2 | `./deploy.sh tier-b-status <run>` | Repeat until it reports `deployed`; it also reports LocalBox progress and every Flux configuration state |
| 3 | `./deploy.sh tier-b-site-up <run> <version>` | Deploys the Azure Local site, configures its SQL Server and succeeds when every Flux configuration is `Compliant` |

The bootstrap wait treats 1200 seconds without progress as stalled; the site
stack, cluster, SQL VM and Flux waits use the same default. Set
`CP_STALL_SECONDS` to override it. The SQL gallery image import wait uses
`CP_IMAGE_STALL_SECONDS`, default 1800 seconds without progress. The host,
site-up and status commands retry recognised transient failures of safe Azure
CLI reads and idempotent writes up to three times, for at most four attempts,
with pauses of 30, 60 and 120 seconds, within the command and wait deadlines.
Non-idempotent Azure changes are not replayed.

If the command prints a manual continuation command, check
`./deploy.sh tier-b-status <run>` and repeat only when the reported state and
the printed reason allow it.

## 16.4 Verify

Run `./deploy.sh verify <run>` for the Tier A checks, including the end-to-end run. Add `--tier-b` to run the Tier B checks as well. The command runs isolation, public exchange, release signature and admission, telemetry, link loss, incident and extension checks in addition to the tests below.

| Command | What it verifies |
| --- | --- |
| `./deploy.sh tier-a-test <run>` | The signed Tier A test job on the site, with content-free results |
| `./deploy.sh tier-a-e2e <run>` | The hello-world partner message through approval, commit, read-back and ledger verification on the Tier A site. About 30 to 35 minutes |
| `./deploy.sh tier-b-e2e <run>` | The hello-world partner message through approval, commit, read-back and ledger verification on the Tier B site. About 30 minutes |
| `./deploy.sh tier-b-policy-check <run>` | The Azure Policy and Gatekeeper admission check on the Tier B site. About 15 minutes |
| `./deploy.sh tier-b-audit-diagnostics <run>` | The Tier B Kubernetes audit and collector diagnostic read. It separately checks workspace tables and the diagnostic setting. About 2 minutes |

The infrastructure guide lists further checks of the Tier A site (isolation, public exchange access, release signature and admission, telemetry, link loss and the incident drill); the order is in the [test session](../infra/README.md#test-session). Read-only commands locate the cause of a failure without changes: `./deploy.sh status`, `./deploy.sh site-diagnostics <run>`, `./deploy.sh site-flow-state <run>`, `./deploy.sh flow-diagnostics <minutes>`, `./deploy.sh tier-b-status <run>` and `./deploy.sh tier-b-site-diagnostics <run>`.

Each command ends with `RESULT command=<command> status=<status> exit=<code>`. Exit code 4 means progress stalled; investigate with the read-only diagnostics before retrying. Exit code 75 means the operation is incomplete or interrupted, and the result includes a `resume` field. Resume with `./deploy.sh` and the printed arguments after checking the reported state. Deployment stages reconcile existing Azure state, and safe idempotent operations can be repeated; do not blindly repeat an operation that requests manual continuation. Set `CP_RELEASE_VERSION` before the first `up` and keep it unchanged when resuming: otherwise a later invocation derives a new release version and run ID.

## 16.5 What the result shows

A passing run shows that the framework, the deployment units and the zone exchange work together on the test sites, that the release is signed and verified before it is applied, and that the hello-world flow ends with a verified ledger. It does not show what [the known limitations](15-implementation-plan.md#known-limitations) list.

## 16.6 Remove the deployment

Run `./deploy.sh down --all` to remove all runs, the cloud zone and the platform, sweep leftovers, list soft-deleted resources and check that the resource group is empty. `./deploy.sh down` without `--all` removes runs only. Run `./deploy.sh verify-empty` to repeat the resource and role-assignment check. The individual removal steps are:

| Step | Command | Removes |
| --- | --- | --- |
| 1 | `./deploy.sh site-down <run>` | Every resource of a Tier A site run |
| 2 | `./deploy.sh tier-b-site-down <run>`, then `./deploy.sh tier-b-down <run>` | The Azure Local site, then the host and its resources. `tier-b-down` also removes the site |
| 3 | `./deploy.sh cloud-zone-down` | The cloud zone, after the site runs are removed |
| 4 | `./deploy.sh platform-down` | The platform, after the dependent stacks are removed |
| 5 | `./deploy.sh status`, then `./deploy.sh sweep` | Lists leftovers, then removes stale or abandoned site runs |
| 6 | `./deploy.sh soft-deleted` | Lists soft-deleted Key Vaults, Azure AI services accounts, API Management services and Log Analytics workspaces. `./deploy.sh soft-deleted purge` requires subscription-level rights; bootstrap can optionally grant the narrowly scoped purge role |

`./deploy.sh down --all --purge` additionally requests purge. Review the list first: some resources, including Azure Local vaults, require manual review and are not purged automatically. A Recovery Services vault can retain protected items and require separate removal according to Azure's recovery and retention procedures before the group is empty.

### Troubleshooting Tier B removal

The removal deletes provisioned clusters, network interfaces and virtual machines
before gallery images, storage containers and logical networks. It retains the
custom location, resource bridge and Azure Local cluster while projected resources
remain. Storage containers and logical networks have a 900-second default wait,
bounded by the command deadline. If a resource remains, rerun `./deploy.sh tier-b-down
<run>`. Orphan removal lists management locks without removing them, then tries
the resource-specific delete and an ordinary Azure Resource Manager delete. If
both are refused, remove the resource in the Azure portal and open a support
request if the provider refuses.

Keep the empty resource group if it will be reused. To remove the group too, run `./deploy.sh retire` to preview retirement. Once all stacks and other resources are removed, `./deploy.sh --yes retire` removes the optional identity's role assignments and deletes the resource group and identity. Review `./deploy.sh soft-deleted` before retirement; soft-deleted resources are not purged by retirement. [Section 12.9](12-test-environment.md#moving-the-test-environment-to-another-subscription) describes the move to another subscription.

---

Reviewed and curated with the help of AI.
