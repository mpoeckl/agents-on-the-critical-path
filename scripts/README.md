# Scripts

Scripts for deployment, verification and teardown of the reference implementation and the cloud site. Every Azure change is represented in tracked templates; scripts orchestrate them and never hold secrets. Each script names its parameters, prerequisites and outputs, gives the same result when it runs again, offers a what-if mode where the change goes through Azure Resource Manager, ends with a non-zero exit code on failure and touches only the resources of its run. Teardown runs after every run, also after a failure.

| Script | Purpose |
| --- | --- |
| `bootstrap-test-subscription.sh` | One-time setup of a test subscription by its owner: resource providers, one resource group for all test resources, and a managed identity that only workflows on the main branch can use, with rights limited to that resource group (plus Reader on the subscription for quota checks); sets the repository variables of the test environment and moves workflows staged in `scripts/setup/workflows`, if present, into `.github/workflows` |
| `ci.sh` | Checks of continuous integration without Azure access, run by the CI workflow for pull requests |
| `dev-setup.sh` | Prepares a development environment; used by the setup steps of the coding agent |
| `inner-loop.sh` | Starts and waits for Tier 0 containers (`up`), starts the pinned small model and verifies its registered digest (`model`), removes containers and volumes (`down`), or prints shell exports for the test settings (`env`) |
| `pull_models.py` | Pulls models registered for `local-inner-loop` from the local Ollama API and verifies their SHA-256 digests |
| `azure-ops.sh` | Allowlisted, read-only Azure checks (quotas, VM sizes, models, resources, deployments) that the "Azure operations" workflow runs for comments of the repository owner; runner-only model digest pinning, comparisons of candidate models and on-demand model profile tests |

`dev-setup.sh` installs missing Ubuntu libraries needed by `mssql-python` and
pulls the inner-loop images when Docker is available. `ci.sh` checks those
libraries, starts the inner loop and runs required integration tests when Docker
is available; its exit trap removes the containers and volumes even on failure.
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

Deployment, verification and teardown scripts follow with the implementation milestones.

---

Reviewed and curated with the help of AI.
