# workflow-host

Runs deterministic workflows with checkpoints and hosts the bounded agents.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Tool gateway; Model endpoints of its zone; Its own tables, the inbox, the outbox and the action request table; Run registration of decision-service; Released references (read) |
| Must not call | Systems of record; Action interfaces; Exchange queues |
| Guidance | [Agent and rules framework](../../../docs/04-agent-and-rules-framework.md) |

## Responsibilities

- Loads released workflow definitions and runs the standard workflow for each; holds no use-case code ([workflow definition](../../../docs/11-extending-the-framework.md#workflow-definition))
- Agent steps with budgets, output validation and citation checks
- Validation of candidate events from the inbox, in one transaction with their effect (local zone); screening and extraction of partner messages (cloud zone)

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
