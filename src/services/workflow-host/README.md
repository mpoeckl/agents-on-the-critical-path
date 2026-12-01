# workflow-host

Runs deterministic workflows with checkpoints and hosts the bounded agents.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Tool gateway; model endpoints of its zone; its own tables, the inbox, the outbox and the action request table; opening and updating cases with their triggers; run registration of `decision-service`; the change feeds of `connector-host` for signal intake; released references |
| Must not call | Systems of record; action interfaces; exchange queues |
| Guidance | [Agent and rules framework](../../../docs/04-agent-and-rules-framework.md) |

## Responsibilities

- Loads released workflow definitions and runs the standard workflow for each; holds no use-case code ([workflow definition](../../../docs/11-extending-the-framework.md#workflow-definition)).
- Runs bounded agent steps with budgets, output validation and citation checks.
- Validates candidate events from the inbox in one transaction with their effect, and consumes connector change feeds for signal intake in the local zone.
- Screens and extracts partner messages in the cloud zone.

## Settings and run command

`DATABASE_CONNECTION_STRING` configures the operational store. `CONFIG_DIRECTORY` selects the configuration root. Readiness checks each setting when it is present; both may be omitted for local health checks. `PORT` selects the HTTP port and defaults to `8000`.

Run the service from the repository root with `uv run --package workflow-host python -m workflow_host`.

The hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
