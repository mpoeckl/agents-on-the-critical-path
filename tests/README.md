# Tests

Basic tests that check the framework and its boundaries; extensive test suites are out of scope. The acceptance matrix is in the [implementation plan](../docs/15-implementation-plan.md#157-basic-tests).

From the repository root, run unit tests with `uv run pytest tests/unit` or all
non-integration tests with `uv run pytest -m "not integration"`. Run tests that
need containers with `uv run pytest -m integration` after starting the required
containers. Integration tests are marked `integration`.

Start the Tier 0 services with `bash scripts/inner-loop.sh up`, then run
`uv run pytest -m integration`. Tests read settings from the environment or
`deploy/inner-loop/.env`. To export the settings for another process, run
`eval "$(bash scripts/inner-loop.sh env)"`. If the services are unavailable,
integration tests skip unless `INNER_LOOP_REQUIRED=1` is set, in which case
they fail. Finish with `bash scripts/inner-loop.sh down` to remove containers
and volumes. The test session creates and drops its own SQL database.
The collector integration test posts synthetic OTLP over HTTP and reads the
filtered JSON files in `deploy/inner-loop/collector-output/`.

The integration tests of a session share that database, and some of them run
passes over all of its rows, such as the read-back of hand-offs or the audit
export. A test therefore leaves nothing behind that such a pass would pick up
later: it releases the legal holds that it sets and ends the read-back of the
hand-offs that it creates.

Inbox integration tests use a unique source, claim only that source and move
every received entry to `applied`, `rejected` or `dead-lettered` before finishing.
Exchange tests use their own source, partner partition, session IDs and dispatcher
holder so shared passes cannot claim another test's work. Every outbox entry a test
creates ends in `sent`, `expired` or `closed`; every Service Bus message it sends
is completed or dead-lettered and settled before the test finishes. The exchange
fixtures in `integration/exchange_test_support.py` create isolated sources and
partners and drain the test's own queues.

Because integration tests share one database, each test also drives the runs of
its own cases (`process_run_requests` with `case_ids`) and asserts only on them,
because earlier tests leave run requests behind, and removes checkpoints with the
recorded outcome.
Change-feed tests start at the head position; configuration releases include a
test-specific identifier. Evaluation runs use their own object IDs, apply inbox
entries at receipt, and create neither approvals nor actions. Tests restore
switches and cancel any actions they request.

Agent integration tests restore the agent-step switch, seed guidance using
test-specific object IDs and units, remove their indexed segments, and begin feed
indexing at the current head. Evaluation cases use a `ScriptedModel` per test and
assert that agent runs complete without fallback. Tests marked `model` use the
pinned inner-loop model. Run the on-demand acceptance evaluation with
`bash scripts/evaluate-agents.sh`; it starts the inner loop and model, runs
`INNER_LOOP_REQUIRED=1 MODEL_REQUIRED=1 uv run pytest -m model -q tests/integration/test_hello_v1_agent.py`,
recomputes the gate against the frozen baseline and removes the containers.

| Folder | Content |
| --- | --- |
| `unit/` | Framework core, rule sets, protocol state machine, release check |
| `integration/` | Protocol, actions, exchange, workflow and evaluation run tests against the inner-loop containers (Tier 0) |
| `contract/` | Schemas of messages, APIs and agent outputs |
| `security/` | Permission matrix, commit boundary, scope, telemetry allowlist |
| `evaluation/` | Evaluation gate cases and the checks of evaluation sets; the runs of `hello-v1` through both flows are integration tests in `integration/` |
| `end-to-end/` | Hello-world flow, link loss and infrastructure checks on the test site; the record of the incident drill |

## Tier B test register

The ingress load balancer check in `./deploy.sh tier-b-e2e <run>` waits for the
networking extension, MetalLB speaker and controller, and ready ingress
endpoints before probing from the SQL Server VM. The operator TLS probe retries
for up to 300 seconds, at least 20 seconds apart, within the remaining command
budget. Timeouts and TLS errors fail only after that window; the pod-network
probe still expects refusal or timeout. Failure prints masked load balancer,
event, endpoint and SQL VM network evidence before the step table.
The mocked checks in `infra/test_tier_b_ingress.py` and
`infra/test_tier_b_e2e.py` cover recovery on the third attempt, window
exhaustion, readiness progress and stalling, diagnosis masking and cleanup.
Each stack apply, including adding and removing the test release, re-applies
the cluster extensions and can interrupt MetalLB announcements. A passing
check does not establish continuous availability during that operation.

---

Reviewed and curated with the help of AI.
