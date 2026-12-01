# workflow-host

Runs deterministic workflows with checkpoints and hosts the bounded agents.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Tool gateway; model endpoints of its zone; its own tables, the inbox, the outbox and the action request table; opening and updating cases with their triggers; run registration of `decision-service`; the change feeds of `connector-host` for signal intake; released references |
| Must not call | Systems of record; action interfaces; exchange queues |
| Guidance | [Agent and rules framework](../../../docs/04-agent-and-rules-framework.md) |

## Responsibilities

- Registers each supported case in `ops.workflow_case` and runs the active, released standard workflow for that case; holds no use-case code ([workflow definition](../../../docs/11-extending-the-framework.md#workflow-definition)).
- Opens each run through `decision-service`, binds tool and rule calls to its run token, stores the labelled input snapshot as evidence, submits the proposal and records the outcome and trace.
- Polls open run requests for registered, non-closed cases so supersession, correction and person-request runs use current configuration releases.
- Uses SQL checkpoints for workflow-host runs and holds a run-scoped application lock while a run executes.
- Validates candidate events from the inbox in one transaction with their effect, and consumes connector change feeds for signal intake in the local zone.
- Screens and extracts partner messages in the cloud zone.

## Settings and run command

`DATABASE_CONNECTION_STRING` configures the operational store. `CONFIG_DIRECTORY` selects the configuration root and defaults to `config`; `CONTRACTS_DIRECTORY` selects the contracts and defaults to `contracts`. Readiness requires the decision types, rule sets and workflow definitions to load.

`DECISION_SERVICE_URL` and `DECISION_SERVICE_TOKEN_FILE` configure run registration. `TOOL_GATEWAY_URL` and `TOOL_GATEWAY_TOKEN_FILE` configure run-bound tools and rules. Each client also accepts an optional `DECISION_SERVICE_CA_FILE` or `TOOL_GATEWAY_CA_FILE`. The run-request worker starts only when the database and both clients are configured. `RUN_REQUESTS_INTERVAL_SECONDS` sets its polling interval and defaults to `10`.

The database, both clients and configuration may be omitted for local health checks. `PORT` selects the HTTP port and defaults to `8000`.

Run the service from the repository root with `uv run --package workflow-host python -m workflow_host`.

The hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
