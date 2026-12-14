# 16. Getting started

This guide describes one path from an empty Azure subscription to a running deployment of the reference implementation, its verification and its removal. It orders the steps and links to the documents that hold the detail; it adds no options of its own. The scripts are authoritative: [`scripts/bootstrap-test-subscription.sh`](../scripts/bootstrap-test-subscription.sh) for the subscription setup, and the [command table](../scripts/README.md#azure-operations-command-table) for the Azure operations commands.

The deployment is a test environment. Its cloud zone runs in an Azure region, and its local zone runs as a Tier A site on Azure virtual machines with K3s, connected to Azure Arc ([section 12.5](12-test-environment.md#125-tier-a-design)). An optional Tier B run adds a nested Azure Local instance ([section 12.4](12-test-environment.md#124-recommended-strategy-test-tiers)). Everything lives in one resource group of one subscription. The [known limitations](15-implementation-plan.md#known-limitations) list what the deployment does not test.

## 16.1 Prerequisites

| Prerequisite | Detail |
| --- | --- |
| Subscription | A dedicated subscription. The person who runs the setup holds Owner, or Contributor together with User Access Administrator or Role Based Access Control Administrator, without conditions |
| Directory | The same person can read the service principals of the directory. External guest accounts often cannot |
| Quota | In the region of the test environment (`swedencentral` by default): 20 vCPUs of the Dsv6 family, 32 vCPUs of the Esv6 family for Tier B only, 52 regional vCPUs in total, and 10 capacity units of `gpt-5.4-mini` with the `DataZoneStandard` deployment type. The setup reports the free quota and what to request; it never requests quota. The sizes come from the test parameter files ([section 12.9](12-test-environment.md#requirements)) |
| Subscription policy | No automation that disables shared key access or public network access of storage accounts. Any external VM stop schedule must exclude Tier B Azure Local resources and may stop Tier A nodes and ordinary test virtual machines ([section 12.8](12-test-environment.md#128-risks-and-limits)) |
| Tools | Azure CLI, `jq`, `curl` and Bash 4 or later, in Azure Cloud Shell (Bash), Linux or WSL. The GitHub CLI signed in with administration rights on the repository, unless the setup runs with `--skip-github` |
| Repository | A fork of the repository that the owner of the subscription controls, cloned locally. The workflows run for comments of the repository owner only, and the identity of the setup trusts workflows on the `main` branch of the repository that the `--repo` option names |

GPU sizes are parameters of the site adapters. The test parameter files use general-purpose sizes, so no GPU quota is needed.

## 16.2 Prepare the subscription

The subscription owner runs the setup once from the root of the clone:

```bash
az login --tenant <tenant ID>    # not needed in Cloud Shell
az account set --subscription <subscription ID>
gh auth login                    # or pass --skip-github
bash scripts/bootstrap-test-subscription.sh --subscription <subscription ID> --repo <owner>/<repository>
```

Without `--repo`, the script uses the repository named in its defaults. The setup creates or checks the following items:

| Item | Content |
| --- | --- |
| Resource providers | Registration of the providers that the deployments use; the setup waits up to 15 minutes until all are registered |
| Resource group | `rg-critical-path-test` by default (`--resource-group`), in `swedencentral` by default (`--location`), with tags for the project, the purpose and the object IDs of the Azure Local and Kubernetes runtime service principals |
| Identity | The user-assigned managed identity `id-critical-path-github` |
| Federated credentials | Two GitHub Actions credentials for the `main` branch only, one by names and one by the immutable owner and repository IDs, because GitHub can issue either form of the subject |
| Role assignments | Contributor and a Role Based Access Control Administrator that cannot assign or remove Owner, User Access Administrator or Role Based Access Control Administrator, both on the resource group; Reader on the subscription |
| Repository variables | `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP` and `AZURE_LOCATION`; with both `--webhook-url` and `--webhook-secret`, the optional secrets `SUPERVISOR_WEBHOOK_URL` and `SUPERVISOR_WEBHOOK_SECRET` |

A second run changes nothing when the setup is correct. The script has these modes:

| Mode | Effect |
| --- | --- |
| Setup (no mode option) | Creates what is missing and ends with the capability and quota table. The table can report gaps without failing the script |
| `--check` | Changes nothing. Reports every item above and the capability table; exits with status 1 for a missing item or a gap, and with status 2 when the check cannot run to completion |
| `--skip-github` | Prints the five repository variables instead of setting them. Set them in the fork before any workflow runs |
| `--remove`, then `--remove --yes` | Previews, then performs the removal described in [section 16.6](#166-remove-the-deployment). `--force` also permits other resources in the group to be deleted. It never changes GitHub |

The default location is `swedencentral`, the default resource group is
`rg-critical-path-test`, and the default repository is
`mpoeckl/agents-on-the-critical-path`. `--location`, `--resource-group` and
`--repo` override those defaults. The webhook URL and secret are optional and
must be supplied together. `--yes` and `--force` are removal options and are
not accepted outside `--remove`; `--help` prints the usage. Setup and check
do not require `--skip-github`, although the option is valid in setup or check
mode.

Run `bash scripts/bootstrap-test-subscription.sh --subscription <subscription ID> --repo <owner>/<repository> --check` until it exits with status 0. Request the quota that the table names in the Azure portal first. [Section 12.9](12-test-environment.md#129-preparing-a-test-subscription) gives the reasons for each requirement.

## 16.3 Deploy

The operations run from issue comments. In the fork, open an issue titled `Azure operations`; the workflow runs only for comments of the repository owner on an issue with this title, signs in with the identity of the setup and posts the result of each command to the issue. Post the commands in this order, and wait for the result of each before the next one.

| Step | Command | Result | Duration in the reference test subscription |
| --- | --- | --- | --- |
| 1 | `/azure setup-check` | Confirms the setup and the quotas from the pipeline without changes. The tags that hold the service principal object IDs show as present but not verified, because the pipeline identity cannot read the directory | Deadline 10 minutes |
| 2 | `/azure platform-up` | Shared platform: Service Bus, private registry, build machine, Key Vault, private DNS and resolver | About 9 minutes for a new platform |
| 3 | `/azure mirror-images`, then `/azure registry-check` | Imports the pinned site images and charts into the private registry and checks that only the build machine reaches it | About 20 minutes |
| 4 | `/azure build-release` | Builds and publishes a signed release on the build machine; the result names the release version | About 10 minutes |
| 5 | `/azure cloud-zone-up <version>`, then `/azure cloud-smoke` | Cloud zone and a smoke test of its model endpoints | About 52 minutes for a new cloud zone, which creates API Management; about 23 minutes for an update |
| 6 | `/azure site-up <run> <version>` | A Tier A site under the run ID `<run>`; an optional third argument selects the profile (`lean`, `gpu` or `fidelity`; the test deploys `lean`) | About 30 minutes for a new site; about 20 minutes for an update |

`/azure tier-a-run <version>` replaces step 6 and the Tier A verification: it deploys a site, runs the Tier A test job and removes the site in one job (deadline 110 minutes).

The release version is optional for `/azure cloud-zone-up` and `/azure site-up`. This guide passes it explicitly so that the cloud zone and the site run the same signed release. A release that changes service code is deployed with `/azure cloud-zone-up` as well as `/azure site-up`; the flow checks refuse to start when the images of the cloud workers differ from the release of the site ([infrastructure guide](../infra/README.md#test-session)).

### Optional Tier B

Tier B deploys a nested Azure Local instance and an Azure Local site. It needs the Esv6 quota and a subscription without the automation described in the prerequisites.

| Step | Command | Result |
| --- | --- | --- |
| 1 | `/azure tier-b-up <run> [<instance region>] [--force]` | Creates the nested Azure Local host (deadline 110 minutes). The instance registers in `westeurope` by default |
| 2 | `/azure tier-b-status <run>` | Repeat until it reports `deployed`; it also reports LocalBox progress and every Flux configuration state |
| 3 | `/azure tier-b-site-up <run> <version>` | Deploys the Azure Local site, configures its SQL Server and succeeds when every Flux configuration is `Compliant` (deadline 110 minutes) |

The bootstrap wait treats 1200 seconds without progress as stalled; the site
stack, cluster, SQL VM and Flux waits use the same default. Set
`CP_STALL_SECONDS` to override it. The SQL gallery image import wait uses
`CP_IMAGE_STALL_SECONDS`, default 1800 seconds without progress. The host,
site-up and status commands retry recognised transient failures of safe Azure
CLI reads and idempotent writes up to three times, for at most four attempts,
with pauses of 30, 60 and 120 seconds, within the command and wait deadlines.
Non-idempotent Azure changes are not replayed.

The site command can reach its 110-minute deadline before finishing. If
continuation starts automatically, wait for the workflow result. If the command
prints a manual continuation command instead, post that command only after
checking `/azure tier-b-status <run>`, and repeat only when the reported state
and the printed reason allow it. Continuation resumes the recorded Tier B
operation and skips completed steps.

## 16.4 Verify

| Command | What it verifies |
| --- | --- |
| `/azure tier-a-test <run>` | The signed Tier A test job on the site, with content-free results |
| `/azure tier-a-e2e <run>` | The hello-world partner message through approval, commit, read-back and ledger verification on the Tier A site. About 30 to 35 minutes |
| `/azure tier-b-e2e <run>` | The hello-world partner message through approval, commit, read-back and ledger verification on the Tier B site. About 30 minutes |
| `/azure tier-b-policy-check <run>` | The Azure Policy and Gatekeeper admission check on the Tier B site. It passed installation and enforcement; the test installed 1.21.0 without a version pin on the stable release train. About 15 minutes |
| `/azure tier-b-audit-diagnostics <run>` | The Tier B Kubernetes audit and collector diagnostic read. It separately checks workspace tables and the diagnostic setting. About 2 minutes |

The infrastructure guide lists further checks of the Tier A site (isolation, public exchange access, release signature and admission, telemetry, link loss and the incident drill); the order is in the [test session](../infra/README.md#test-session). Read-only commands locate the cause of a failure without changes: `/azure status`, `/azure site-diagnostics <run>`, `/azure site-flow-state <run>`, `/azure flow-diagnostics <minutes>`, `/azure tier-b-status <run>` and `/azure tier-b-site-diagnostics <run>`.

## 16.5 What the result shows

A passing run shows that the framework, the deployment units and the zone exchange work together on the test sites, that the release is signed and verified before it is applied, and that the hello-world flow ends with a verified ledger. It does not show what [the known limitations](15-implementation-plan.md#known-limitations) list.

## 16.6 Remove the deployment

Every Tier A run ends with its removal. Remove in the reverse order of the deployment, and wait for each command:

| Step | Command | Removes |
| --- | --- | --- |
| 1 | `/azure site-down <run>` | Every resource of a Tier A site run |
| 2 | `/azure tier-b-site-down <run>`, then `/azure tier-b-down <run>` | The Azure Local site, then the host and its resources. `tier-b-down` also removes the site |
| 3 | `/azure cloud-zone-down` | The cloud zone, after the site runs are removed |
| 4 | `/azure platform-down` | The platform, after the dependent stacks are removed |
| 5 | `/azure status`, then `/azure sweep` | Lists leftovers, then removes stale or abandoned site runs |
| 6 | `/azure soft-deleted` | Lists the soft-deleted Key Vaults, Azure AI services accounts and API Management services. `/azure soft-deleted purge` purges them only when the pipeline identity has the subscription-level rights; otherwise the owner purges them with the commands that the setup script lists |

### Troubleshooting Tier B removal

The removal deletes provisioned clusters, network interfaces and virtual machines
before gallery images, storage containers and logical networks. It retains the
custom location, resource bridge and Azure Local cluster while projected resources
remain. Storage containers and logical networks have a 900-second default wait,
bounded by the command deadline. A deadline requests an automatic continuation
subject to the workflow guards. If a resource remains, rerun `/azure tier-b-down
<run>`. Orphan removal lists management locks without removing them, then tries
the resource-specific delete and an ordinary Azure Resource Manager delete. If
both are refused, remove the resource in the Azure portal and open a support
request if the provider refuses.

To retire the setup, the owner runs `bash scripts/bootstrap-test-subscription.sh --subscription <subscription ID> --remove` to preview and the same command with `--yes` to remove the role assignments of the identity and the resource group. Without other resources in the group, `--force` is not needed. The script lists soft-deleted resources and their purge commands without purging them, and leaves the GitHub variables as they are. [Section 12.9](12-test-environment.md#moving-the-test-environment-to-another-subscription) describes the move to another subscription.

---

Reviewed and curated with the help of AI.
