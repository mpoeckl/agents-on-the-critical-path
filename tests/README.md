# Tests

Basic tests that check the framework and its boundaries; extensive test suites are out of scope. The acceptance matrix is in the [implementation plan](../docs/15-implementation-plan.md#157-basic-tests).

From the repository root, run unit tests with `uv run pytest tests/unit` or all
non-integration tests with `uv run pytest -m "not integration"`. Run tests that
need containers with `uv run pytest -m integration` after starting the required
containers. Integration tests are marked `integration`.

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
