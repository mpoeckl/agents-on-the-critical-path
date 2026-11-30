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

| Folder | Content |
| --- | --- |
| `unit/` | Framework core, rule sets, protocol state machine, release check |
| `integration/` | Protocol, actions, exchange and workflow tests against the inner-loop containers (Tier 0) |
| `contract/` | Schemas of messages, APIs and agent outputs |
| `security/` | Permission matrix, commit boundary, scope, telemetry allowlist |
| `evaluation/` | The evaluation set `hello-v1` through both flows; evaluation gate cases |
| `end-to-end/` | Hello-world flow, link loss and infrastructure checks on the test site; the record of the incident drill |

---

Reviewed and curated with the help of AI.
