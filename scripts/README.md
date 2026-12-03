# Scripts

Scripts for deployment, verification and teardown of the reference implementation and the cloud site. Every Azure change is represented in tracked templates; scripts orchestrate them and never hold secrets. Each script names its parameters, prerequisites and outputs, gives the same result when it runs again, offers a what-if mode where the change goes through Azure Resource Manager, ends with a non-zero exit code on failure and touches only the resources of its run. Teardown runs after every run, also after a failure.

| Script | Purpose |
| --- | --- |
| `bootstrap-test-subscription.sh` | One-time setup of a test subscription by its owner: resource providers, one resource group for all test resources, and a managed identity that only workflows on the main branch can use, with rights limited to that resource group (plus Reader on the subscription for quota checks); sets the repository variables of the test environment and moves workflows staged in `scripts/setup/workflows`, if present, into `.github/workflows`. The identity lives in the test resource group: cleanup commands select resources by stack and tag and never by resource group. The deployment commands assign the identity the Azure Deployment Stack Owner and Resource Policy Contributor roles on the group through its right to assign roles |
| `ci.sh` | Checks of continuous integration without Azure access, run by the CI workflow for pull requests |
| `dev-setup.sh` | Prepares a development environment; used by the setup steps of the coding agent |
| `inner-loop.sh` | Starts and waits for Tier 0 containers (`up`), starts the pinned small model and verifies its registered digest (`model`), removes containers and volumes (`down`), or prints shell exports for the test settings (`env`) |
| `evaluate-agents.sh` | Runs the on-demand `hello-v1` agent evaluation with the pinned model, reports the gate and measures, then removes the inner loop |
| `/azure tier-a-test <run>` | Starts the signed, on-demand Tier A test Job for a deployed cloud site, waits for its checks and collects the content-free results from the platform workspace; removes the test configuration on success or failure |
| `/azure release-signature-check <run>` | Applies the release's invalidly signed copy to `release-check`, verifies that Flux rejects it without changing the applied revision or marker, then restores the release configuration |
| `/azure cancel-check <version>` | Interrupts a deploying site with a process-group kill, sweeps only that run and verifies that no stack, connected cluster or tagged resource remains; 75-minute deadline |
| `/azure tier-a-run <version>` | Deploys, tests and removes a new run in one job, with teardown after failure or a signal and a 110-minute deadline |
| `/azure cloud-provision-logs [<execution>]` | Reports a cloud provisioning job execution, by default the latest: its state, the allowlisted provisioning lines while its replica's log stream is still readable, and its platform events (image pull, container start and exit) from the platform workspace |
| `/azure cloud-events <app or job> [<hours>]` | Lists the platform events of a cloud worker app or job from the platform workspace, by default of the last six hours: revisions, replicas, image pulls, probes, container starts and exits; console output is not collected |
| `pull_models.py` | Pulls models registered for `local-inner-loop` from the local Ollama API and verifies their SHA-256 digests |
| `azure-ops.sh` | Allowlisted, read-only Azure checks (quotas, VM sizes, models, resources, deployments) that the "Azure operations" workflow runs for comments of the repository owner; runner-only model digest pinning, candidate comparisons, model profile tests and agent evaluation |

`dev-setup.sh` installs missing Ubuntu libraries needed by `mssql-python` and
pulls the inner-loop images when Docker is available. When Docker is available,
`ci.sh` checks those libraries and then runs two jobs in the background while the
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
`up`, `pull` and development setup do not start or pull it. Run
`bash scripts/inner-loop.sh model` to start it on demand and pull the model tags
only when their API digests match the register. `all-minilm:22m` and
`qwen2.5:7b-instruct` are pinned by model digest; `/azure model-trial` compares
candidate models before one enters the register. Run
`/azure model-profile-tests` in an operations issue to execute the marked client
profile tests on the runner and clean up the model container and volume.
After `scripts/dev-setup.sh`, run `bash scripts/evaluate-agents.sh` to evaluate
`hello-v1` with `hello-explorer@5` and the pinned model. `/azure evaluate-agents` runs the same script
from the default branch and posts the gate result, measure values, run time and
report file in a nested collapsed block in the operations issue. It makes no
Azure changes. The report is evidence, not a baseline; the supervisor commits it to
`samples/hello-world/evaluation/hello-v1.hello-explorer.report.json` and records
the result in `evaluationResults` of the model in `config/models/register.yaml`.
Both commands accept `--cases base-supported,stop-missing-input --repeats 1 --trace`
for a diagnostic run. Case identifiers are comma-separated (at most eight), and
repeats must be between one and five. Reducing cases or overriding repeats writes
`hello-v1.hello-explorer.diagnostic.json`, prints the gate for information and
exits according to the test result rather than the gate. `--trace` writes
`hello-v1.hello-explorer.trace.jsonl` next to the report and includes a bounded
model trace in the command output. The trace contains synthetic test messages
and model responses; it is a local test artefact, not telemetry. Evaluation
disables OpenTelemetry export.

Deployment, verification and teardown scripts follow with the implementation milestones.

---

Reviewed and curated with the help of AI.
