# Scripts

Scripts deploy, verify and tear down the reference implementation and the cloud
site. Azure changes are represented in tracked templates; scripts orchestrate
them and do not hold secrets. Run the commands below as `./deploy.sh <command>`.

The root `./deploy.sh` entry point runs the same command files from a workstation
or Azure Cloud Shell. Copy `deploy.env.example` to `deploy.env`, set the target
subscription, location and resource group, then use `./deploy.sh help` to list
commands and their usage.

Deployment commands reconcile existing Azure state when they run again. Every command ends
with a non-zero exit code on failure and changes only resources of the test
environment. `./deploy.sh platform-whatif` and `./deploy.sh site-whatif` preview changes
through Azure Resource Manager before they are applied. Teardown follows every
Tier A run, also after a failure, and `./deploy.sh sweep` removes what a cancelled job
leaves behind.

The [getting started guide](../docs/16-getting-started.md) gives the order in which to run the commands from an empty resource group.

The workstation composites are `./deploy.sh up [--tier-b]`,
`./deploy.sh verify <run> [--tier-b]` and `./deploy.sh down [--all [--purge]]`.

Commands use the Azure CLI account signed in by the operator's shell. Optional
GitHub federation supports unattended automation: when its identity variables
are present, commands refresh the short-lived federated sign-in between waits
and before deployments, passing the token only through a private file.

Subscription preparation is administered by the operator's Azure identity. For
`./deploy.sh prepare`, GitHub federation setup or retirement, the operator
must have Owner, or Contributor together with User Access Administrator or Role
Based Access Control Administrator, at subscription scope. The accepted operator
assignments must not have a role-assignment condition.

GitHub federation creates a separate deployment identity. Its deployment roles
are Contributor on the resource group, Role Based Access Control Administrator
on the resource group with the bootstrap's condition preventing write or delete
assignments for Owner, User Access Administrator and Role Based Access Control
Administrator, and Reader on the subscription for quota checks.

`./deploy.sh check` and `./deploy.sh setup-check` use deployment requirements,
not subscription-preparation administration. Roles may be assigned directly or
inherited from a subscription or management group:

- For a user account, direct or inherited Owner at the resource group scope is
  sufficient for resource deployment. Otherwise the account needs direct or
  inherited Contributor at the resource group, plus direct or inherited User
  Access Administrator, or direct or inherited unconditioned Role Based Access
  Control Administrator. The exact setup condition for Role Based Access Control
  Administrator is also accepted. Any other condition is rejected. A separate
  direct or inherited Reader or broader read role at the subscription scope or
  inherited above it is required for subscription quota checks.
- For a deployment identity, direct or inherited Owner at the resource group is
  sufficient for resource deployment. Otherwise `github-federation` grants
  direct Contributor and conditionally constrained Role Based Access Control
  Administrator on the resource group. An unconditioned Role Based Access Control
  Administrator assignment or the exact setup condition is also accepted;
  inherited assignments at the permitted scopes are accepted, but other
  conditions are rejected. Subscription quota checks separately require direct
  or inherited Reader or a broader read role at the subscription scope or above.
  Platform deployment grants Azure Deployment Stack Owner, Resource Policy
  Contributor and Monitoring Data Reader
  on the resource group when those assignments are needed.

Reader at the subscription scope covers the global name checks of `platform-up` and
`cloud-zone-up`, except the Azure AI account check, which needs
`Microsoft.CognitiveServices/checkDomainAvailability/action`, for example through
Contributor or Owner at the subscription scope. Without it, the check reports the account
name as not verified and the deployment continues.

Purge rights are separate. The subscription owner can run
`./deploy.sh soft-deleted purge` directly. To grant the deployment identity a
narrow purge capability, run the bootstrap script directly with
`--github-federation --subscription-purge-role`; this creates a custom
subscription role containing only Key Vault, Azure AI services and API Management
purge actions. `./deploy.sh github-federation` does not expose the purge flag.

Commands run scripts on the Linux machines of the test environment, such as the
node of a cloud site or the build machine, through Run Command. Run Command runs
a script that has no interpreter line with `/bin/sh` and reports success
whenever the script ran, so every script that a command generates for such a
machine starts with `#!/usr/bin/env bash`, and a step decides by the result that
its script prints, not by the state of the Run Command call.

A build machine that has just started can fail the first read of a release summary,
so a command repeats a failed or invalid read up to three times, 30 seconds apart,
within its deadline. `CP_RELEASE_READ_ATTEMPTS` and `CP_RELEASE_READ_PAUSE` override
these defaults; invalid values use the defaults. The attempt count must be positive,
and the pause can be zero. A retry stops when a read is terminated by a signal or the
remaining deadline is no longer than the pause. On final failure the command prints
the problem and, if a response was received, its shape: the Run Command status and
the number of non-empty output and error lines, or whether the response is not JSON
or holds no status. It also prints the last five non-empty error lines, shortened
and masked like the diagnostics of a failed build step, never the standard output.
After more than one attempt it prints the attempt count. The summary script reports
the line of a failed step and the free space of its tool directory, and after a
refused registry login whether the login server resolves to a private or public
address, or not at all, and whether it answers HTTPS, without addresses. The release
build repeats a refused registry login up to five times, 20 seconds apart
(`CP_REGISTRY_LOGIN_ATTEMPTS`, `CP_REGISTRY_LOGIN_PAUSE`), and reports the same state
after the last attempt; the command then prints the Azure state of the path to the
registry, as `./deploy.sh registry-check` does. Unreadable private endpoint connection,
DNS record and effective route responses are reported as `unavailable`, rather than
as an absent connection, record or route.

Tier B waits use reported progress rather than elapsed time alone. The host
bootstrap wait treats no change for 1200 seconds as stalled; `CP_STALL_SECONDS`
overrides that limit. The site stack, connected cluster, SQL VM and Flux waits use
the same 1200-second default and override. The SQL gallery image import wait tracks
increasing progress percentage or downloaded size and treats 1800 seconds without
progress as stalled; `CP_IMAGE_STALL_SECONDS` overrides that limit. The Kubernetes
node image readiness wait treats 3600 seconds without change as stalled;
`CP_KUBERNETES_IMAGE_STALL_SECONDS` overrides that limit. The SQL extension
wait also uses a 3600-second window, overridden by
`CP_SQL_EXTENSION_STALL_SECONDS`. An optional
maximum run time can end a wait before its stall limit. At that limit, a resumable
command exits 75 and prints its continuation in the `RESULT` line.
`./deploy.sh --max-minutes` accepts a positive number of minutes; zero is invalid
and exits with a usage error rather than disabling the limit.
Tier B administrator secrets expire after two days by default.
`CP_TIER_B_SECRET_EXPIRY_DAYS` sets their lifetime in days (1 to 999) for both
creation and renewal.

In the site stack apply and resume waits, a non-final resource operation in the
deployment or its nested deployments counts as activity even if its state does
not change. The stall window applies only when no operation is active and nothing
changes. An active operation continues until it reaches a terminal state or the
command reaches its maximum run time. At a maximum run time, rerun the command
to resume from Azure state.
Progress lines name at most five active operations. Stack wait stop reports list
active and failed operations with resource type, short name, state, duration and
status code. These details are masked and contain no status messages.

`tier-b-up`, `tier-b-site-up` and `tier-b-status` retry recognised transient
failures of safe Azure CLI reads and idempotent writes up to three times, for at
most four attempts, with pauses of 30, 60 and 120 seconds. Retries remain within
the command and wait deadlines; non-idempotent Azure changes are not replayed.
Missing-resource responses use the sanitised code `ResourceNotFound`, including
not-found codes, message-only errors and HTTP 404 responses. Reads retry these
responses only with `CP_AZ_RETRY_NOT_FOUND=true` immediately after a create.
An absent deployment stack therefore remains distinguishable from an unreadable
stack on a first deployment. Unreadable stack state and generation errors report
only a sanitised error code, not the Azure CLI message.

The result line has the form `RESULT command=<command> status=<status> exit=<code>`.
Exit code 4 means progress stalled and needs investigation. Exit code 75 means an
operation is incomplete; the result includes a `resume` field. Check the reported
state and use `./deploy.sh` with the printed arguments to resume from Azure state.

Some subscriptions schedule regular virtual machines, including the build
machine and Tier A nodes, to be deallocated. A Tier A site whose node was
stopped is removed and deployed again.

## Azure operations command table

`./deploy.sh info <name> [arguments]` runs a read-only information command:
`whoami`, `quota`, `skus`, `models`, `rg` or `deployments`.
`./deploy.sh prepare` prepares the subscription, and `./deploy.sh check` inspects it.
`./deploy.sh down [--all [--purge]]` removes deployed runs; `--all` also removes
the platform and cloud zone, previews Recovery Services vault removal, and verifies
cleanup. The vault removal preview is not approved unless global `--yes` is supplied.
`--purge` explicitly purges soft-deleted resources.
Two operators must not run mutating commands against the same resource group.
Tier B policy checks support one operator per resource group, serialised by the
local deployment lock. This lock does not coordinate operators on different machines.

| Command | Purpose | Changes Azure | Deadline (minutes) |
| --- | --- | --- | --- |
| `./deploy.sh help` | Lists available operations commands. | No | |
| `./deploy.sh info <name> [arguments]` | Displays read-only subscription and resource information. | No | |
| `./deploy.sh info whoami` | Shows the subscription state and signed-in identity type. | No | |
| `./deploy.sh info quota <region> [<region> ...]` | Lists relevant VM-family and small Azure OpenAI quotas. | No | |
| `./deploy.sh info skus <region> <size> [<size> ...]` | Lists VM size availability, trusted launch support, generations and restrictions. | No | |
| `./deploy.sh info models <region>` | Lists small Azure OpenAI models and embedding models available in a region. | No | |
| `./deploy.sh info rg` | Lists resources in the test resource group. | No | |
| `./deploy.sh info deployments` | Lists test resource group deployments and failed deployment errors. | No | |
| `./deploy.sh build-release` | Builds and publishes a signed release on the private build machine. | Yes | 85 |
| `./deploy.sh cancel-check <version> [after-arc]` | Interrupts a deploying site before or after Arc connects, sweeps the run and verifies cleanup. | Yes | 75 |
| `./deploy.sh check` | Checks local tools, subscription access, deployment capabilities and soft-deleted resources. | No | |
| `./deploy.sh up [--tier-b]` | Deploys the platform, release, cloud zone and Tier A site in order. | Yes | |
| `./deploy.sh verify <run> [--tier-b]` | Runs the documented Tier A checks and optionally the Tier B checks in order. | Yes | |
| `./deploy.sh verify-empty` | Verifies that the test resource group has no managed or unmanaged resources or orphaned role assignments. | No | |
| `./deploy.sh down [--all [--purge]]` | Removes deployed runs, optionally removes all stacks and purges soft-deleted resources. | Yes | |
| `./deploy.sh vault-remove [--preflight]` | Previews Recovery Services vault and backup-data removal by default; `./deploy.sh --yes vault-remove` deletes backup data and reports when retention prevents deletion. | Yes | 60 |
| `./deploy.sh cloud-events <app or job> [<hours>]` | Lists the platform events of a cloud worker app or job from the platform workspace, by default of the last six hours. | No | 10 |
| `./deploy.sh cloud-provision-logs [<execution>]` | Reports a cloud provisioning job execution, by default the latest: its state, its allowlisted provisioning lines and its platform events. | No | 15 |
| `./deploy.sh cloud-smoke` | Runs the cloud-zone model endpoint smoke job. | Yes | 10 |
| `./deploy.sh cloud-zone-down` | Removes the cloud zone stack after dependent site runs are removed. | Yes | 60 |
| `./deploy.sh cloud-zone-up [<release version> \| --remove-apps]` | Creates or updates the cloud zone stack. `--remove-apps` removes existing worker apps during an unversioned update. | Yes | 75 |
| `./deploy.sh exchange-public-check` | Checks that Service Bus refuses public endpoint requests with and without an Azure CLI token. | No | 5 |
| `./deploy.sh extension-versions <extension> [<extension> ...] \| --site <run>` | Lists published Azure CLI extension versions and package digests for the bill of materials; a name with dots, such as `microsoft.flux`, is a cluster extension type, listed with its versions on the stable release train in the region; `--site <run>` lists the extensions installed on the site's connected cluster with their pinned and installed versions. | No | |
| `./deploy.sh file-digests <https URL> [<https URL> ...]` | Downloads release files on the operator machine and prints their size and SHA-256 digest. | No | |
| `./deploy.sh flow-diagnostics <minutes>` | Locates where a message flow stopped, without content: the message counts and last access of each exchange queue and the allowlisted spans and log events of the units in the platform workspace for the last 5 to 1440 minutes. | No | 15 |
| `./deploy.sh github-federation --repo <owner/repo> [--identity-name <name>] [--check \| --confirm-subjects] [--skip-github]` | Creates or checks the optional GitHub workload identity federation after displaying the expected repository subjects. | Yes | |
| `./deploy.sh image-digests <image reference> [<image reference> ...]` | Prints image index and platform image digests on the operator machine. | No | |
| `./deploy.sh incident-drill <run>` | Closes open test cases first, then records a synthetic near miss, contains the agent step, preserves the case, gates reinstatement and cleans up the test run. | Yes | 100 |
| `./deploy.sh link-loss-check <run>` | Closes open test cases first, then verifies that local work continues during exchange link loss and delivery resumes without duplicates after restoration. | Yes | 110 |
| `./deploy.sh mirror-images` | Imports pinned site images and charts into the private platform registry. | Yes | 90 |
| `./deploy.sh partner-path-logs [<hours>]` | Lists the partner path records of Application Gateway, its firewall and API Management from the platform workspace, without content, by default of the last two hours. | No | 10 |
| `./deploy.sh prepare` | Registers deployment providers and prepares the tagged resource group without federation. | Yes | |
| `./deploy.sh platform-down` | Removes the platform layer after dependent stacks have been removed. | Yes | |
| `./deploy.sh platform-up [fidelity] [--force]` | Creates or updates the platform layer stack; `fidelity` selects the larger platform profile, and `--force` permits updates while dependent sites exist. | Yes | 75 |
| `./deploy.sh platform-whatif [fidelity]` | Previews platform changes and removes its temporary what-if stack. | Yes | |
| `./deploy.sh providers` | Lists registration state for resource providers used by test deployments. | No | |
| `./deploy.sh registry-check` | Checks that only the build machine can reach the private registry, requiring all four fixed result lines and no unknown lines. When the build machine check fails, it reports which of its steps passed and the Azure state of the path: the registry's private endpoint connections, whether the private DNS record matches the private endpoint, and the source and next hop type of the build machine's route to it, without addresses. | Yes | 20 |
| `./deploy.sh release-admission-check <run>` | Verifies that admission refuses another unit's image and that a workload release cannot change an admission policy, then restores the release configuration. | Yes | 70 |
| `./deploy.sh release-signature-check <run>` | Verifies that Flux rejects an invalidly signed release without applying it, then restores the release configuration. | Yes | 40 |
| `./deploy.sh retire` | Previews or removes the prepared test resource group after deployments and role assignments are removed. | Yes | |
| `./deploy.sh setup-check` | Inspects the test subscription setup and deployment capabilities without changes; reports gaps without failing the command. | No | 10 |
| `./deploy.sh site-diagnostics <run>` | Reports the stack and connection state, the compliance of every Flux configuration, the Azure state of the monitoring extension and the node diagnostics of an existing cloud-site run, without changing it. If Arc is absent or disconnected, reports content-free first-boot, k3s, Arc agent and DNS/HTTPS probe results through a fixed read-only script on each existing run node. | No | 20 |
| `./deploy.sh site-down <run>` | Removes every resource belonging to a cloud-site run. | Yes | 25 |
| `./deploy.sh site-flow-state <run>` | Prints the newest inbox entries, decision log records and workflow cases of a cloud site's database as message types, statuses, event types, outcome codes and times, withholding any other value, to locate where a flow stopped on the site, and the newest events of the decision service namespace as object kind and reason, probe failures as probe and failure kind, and the counts of its failure lines. | No | 15 |
| `./deploy.sh site-isolation-check <run>` | Checks that the cloud site's network security group drops connections from the cloud zone. | Yes | 15 |
| `./deploy.sh site-up <run> [<release version>] [<profile>]` | Creates a cloud site for a Tier A run. Failure reporting and cleanup use a separate 1800-second budget that can extend beyond `--max-minutes`. | Yes | 80 |
| `./deploy.sh site-whatif <lean\|fidelity\|gpu>` | Summarises cloud-site changes without deploying them. | No | 55 |
| `./deploy.sh soft-deleted [purge]` | Lists matching soft-deleted resources, or purges them when requested and permitted. | Yes | 30 |
| `./deploy.sh status` | Lists test environment stacks, runs, machines, gateways, unmanaged and soft-deleted resources. | No | |
| `./deploy.sh sweep [--all\|<run>]` | Removes stale or abandoned cloud-site runs, or removes the selected run. | Yes | |
| `./deploy.sh tier-a-run <version>` | Deploys, tests and removes a Tier A run in one job. Deployment waits reserve five minutes of the step limit for a failure report; a blocking Azure call can still interrupt it. | Yes | 110 |
| `./deploy.sh tier-a-test <run>` | Runs the signed Tier A test job and collects its content-free results; when the job or its results do not arrive in time, prints the Flux configuration states, the Container insights records of the site in the platform workspace, the Azure state of the monitoring extension and the node diagnostics. Tier A test configuration cleanup and site-up failure reporting and cleanup use separate 1800-second budgets that can extend beyond `--max-minutes`. | Yes | 30 |
| `./deploy.sh telemetry-canary-check <run>` | Sends filtered and raw telemetry canaries through the site and cloud collectors, then scans the candidate monitoring tables that the workspace has and checks metrics. | Yes | 60 |
| `./deploy.sh tier-a-e2e <run>` | Closes open test cases first, then runs the hello-world partner message through approval, commit, read-back and ledger verification on the Tier A site. | Yes | 110 |
| `./deploy.sh tier-b-audit-diagnostics <run> [probe]` | Reports Azure Local Kubernetes audit settings, offered categories, extension health, collector pod log summaries, audit record counts, workspace cap state and `_LogOperation` diagnostics without content; `probe` creates and deletes one ConfigMap in `tier-a-tests`. | Yes | 20 |
| `./deploy.sh tier-b-down <run>` | Removes LocalBox resources in dependency order, preserving the custom location, resource bridge, cluster and host stack while projected resources remain. Storage containers and logical networks have a 900-second default wait within the command deadline. At a blocking deadline it exits 75 and prints a resume command. Orphans use the resource-specific delete and then an ordinary ARM delete, with lock reporting before each attempt. A refused orphan delete requires the portal or a support request. Rerun the command if resources remain. Removes role assignments and disables the password secret after resource cleanup; their failures still fail the command. | Yes | 60 |
| `./deploy.sh tier-b-e2e <run>` | Checks the local ingress load balancer addresses and TLS response from the operator network using the SQL Server VM, and verifies that the pod network is refused by the source ranges. Closes open test cases first, then runs the hello-world partner message through approval, commit, read-back and ledger verification on the Tier B site. | Yes | 110 |
| `./deploy.sh tier-b-k8s-upgrade <run> [<version>]` | Upgrades the Tier B cluster control plane and node pools to an offered Kubernetes version and reports their state, Arc connection and Flux compliance. | Yes | 110 |
| `./deploy.sh tier-b-policy-check <run>` | Checks the stable Azure Policy extension and Gatekeeper admission with a temporary namespace-limited assignment; removes the assignment and retains a successful extension. Uses the digest-pinned `tier-a-tests` release image and checks its admission by server-side dry run before assignment, reporting `probe admitted without constraint` as Yes, No or Not run. The assignment allows the other release images and excludes the probe. Do not run while a Tier A test job runs in `tier-a-tests`. Reads the built-in definition first and creates and removes the assignment through Azure Resource Manager, as the site template does. Starts the build machine to read the release if needed and deallocates it afterwards. | Yes | 60 |
| `./deploy.sh tier-b-site-down <run>` | Removes the Azure Policy extension, Azure Local site stack, the site's Arc SQL Server instances after its SQL Server VM, SQL image import disk, run-specific registry token and temporary SQL administrator secret; retains the reusable SQL gallery image. | Yes | 60 |
| `./deploy.sh tier-b-site-diagnostics <run>` | Reports the cluster's distribution, extensions and offered extension versions, the Flux objects of the Azure Local site that are not compliant, and the platform workspace's Container insights counts by table for all clusters and counts and newest times for this cluster over the last two hours, this cluster's records per hour over the last day, the workspace's daily cap state and billable volume by data type over the last 24 hours, and the Azure state of the monitoring extension and its data collection rules. Through the cluster-connect proxy, reports pods and Flux objects that are not ready, latest warning events, the state of the monitoring agent and masked log lines of a model server that restarts or is not ready, without other container logs or secret values. | No | 20 |
| `./deploy.sh tier-b-status <run>` | Reports LocalBox progress, site release suspension and every Flux configuration state without exposing logs or credentials. | No | 15 |
| `./deploy.sh tier-b-site-up <run> <release version>` | Checks prerequisites and pinned versions, waits up to 20 minutes for an existing SQL Server extension operation before each site stack apply and repeats the apply once after an extension `HCRP409` conflict. Uses progress-based waits for the site stack, cluster, SQL VM and Flux configurations, and a separate image import progress wait. Stages the site and operator secrets, configures SQL Server through Azure Arc Run Command and resumes workload releases. | Yes | 110 |
| `./deploy.sh tier-b-up <run> [<instance region>] [--force]` | Creates the nested Azure Local host and waits for its bootstrap extension. The progress-based wait stalls after 20 minutes without a change. `--force` is accepted and has no additional effect. | Yes | 110 |
| `./deploy.sh vm-image-versions <publisher> <offer> <sku>` | Lists recent marketplace VM image versions in the test region. | No | |

`./deploy.sh soft-deleted purge` requires subscription-scope purge rights. If the
deployment identity does not have them, the subscription owner can run it. The resource
prefixes and required rights are described in the [infrastructure guide](../infra/README.md).
Soft-deleted `localbox-kv-` vaults are listed for manual review and are not
purged by this command because the name alone does not establish ownership.
Tier B removal disables, but retains, its per-run administrator secrets in the
platform vault; operators may delete them under their retention policy.

When the operator probe of `./deploy.sh tier-b-e2e <run>` does not return `yes tls-ok`,
the masked ingress diagnosis also prints:

- The Service's `externalTrafficPolicy` and `internalTrafficPolicy`.
- `ready-endpoint-node` for each ready, non-terminating EndpointSlice endpoint.
- `announcing-node` from the matching `servicel2statuses.metallb.io` status in
  `kube-system`, or `unavailable` when it cannot be read.
- `announcing-node-hosts-endpoint=yes|no|unknown`, with `unknown` when node
  evidence is missing.

Node names pass through `safe_name`; these lines add no addresses or event
message content.

## Local scripts

| Script | Purpose |
| --- | --- |
| `bootstrap-test-subscription.sh` | Subscription preparation used by `./deploy.sh prepare` and `./deploy.sh github-federation`. Federation is opt-in. Use `./deploy.sh github-federation --repo <owner/repo>` to display and confirm the two expected subjects before setup changes. For non-interactive use, review the subjects and pass `--confirm-subjects`. Use `./deploy.sh github-federation --repo <owner/repo> --check` to inspect the identity and all its credentials; unexpected or unreadable credentials are reported as gaps. `--skip-github` prints repository variables for manual entry. The identity has resource-group-scoped rights and subscription Reader access for quota checks. |
| `ci.sh` | Runs local checks without Azure access |
| `inner-loop.sh` | Starts and waits for Tier 0 containers (`up`), starts the pinned small model and verifies its registered digest (`model`), removes containers and volumes (`down`), or prints shell exports for the test settings (`env`) |
| `evaluate-agents.sh` | Runs the on-demand `hello-v1` agent evaluation with the pinned model, reports the gate and measures, then removes the inner loop |
| `bash scripts/models.sh <command> [args]` | Runs model digest pinning, candidate trials, client profile tests or agent evaluation on the operator machine |
| `pull_models.py` | Pulls models registered for `local-inner-loop` from the local Ollama API and verifies their SHA-256 digests |

The test identity is limited to the test resource group, with Reader on the
subscription for quota checks. Cleanup commands select resources by stack and
tag, not by resource group.

When Docker is available, `ci.sh` checks the Ubuntu libraries needed by
`mssql-python` and then runs two jobs in the background while the
Python and infrastructure checks run: the build of the service images with the pull
of the inner-loop images, and the inner loop with the required integration tests,
the longest part of the checks. It then checks the images and prints the output of
the integration tests, including their ten slowest tests. A failed check ends the
run at once; the exit trap stops the background jobs and removes the containers and
volumes even on failure.
This also removes any existing local inner-loop data; do not run it while
another inner-loop session is using the services.

The Ollama service uses the image index digest in
`config/models/register.yaml` and is in the Compose `model` profile, so normal
`up` and `pull` do not start or pull it. Run
`bash scripts/inner-loop.sh model` to start it on demand and pull the model tags
only when their API digests match the register. `all-minilm:22m` and
`qwen2.5:7b-instruct` are pinned by model digest; `bash scripts/models.sh model-trial`
compares candidate models before one enters the register. Run
`bash scripts/models.sh model-profile-tests` to execute the marked client profile
tests on the operator machine and clean up the model container and volume.
Run `bash scripts/evaluate-agents.sh` to evaluate
`hello-v1` with `hello-explorer@5` and the pinned model. `bash scripts/models.sh evaluate-agents`
runs the same script. It makes no Azure changes. The report is evidence, not a
baseline.
Both commands accept `--cases base-supported,stop-missing-input --repeats 1 --trace`
for a diagnostic run. Case identifiers are comma-separated (at most eight), and
repeats must be between one and five. Reducing cases or overriding repeats writes
`hello-v1.hello-explorer.diagnostic.json`, prints the gate for information and
exits according to the test result rather than the gate. `--trace` writes
`hello-v1.hello-explorer.trace.jsonl` next to the report and includes a bounded
model trace in the command output. The trace contains synthetic test messages
and model responses; it is a local test artefact, not telemetry. Evaluation
disables OpenTelemetry export.

---

Reviewed and curated with the help of AI.
