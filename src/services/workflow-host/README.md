# workflow-host

Runs deterministic workflows with checkpoints and hosts the bounded agents.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Tool gateway; Model endpoints of its zone; Its own tables |
| Must not call | Systems of record; Action interfaces; Exchange queues |
| Guidance | [Agent and rules framework](../../../docs/04-agent-and-rules-framework.md) |

## Responsibilities

- Workflows of the agent and rules framework
- Agent steps with budgets, output validation and citation checks
- Validation of candidate events (local zone); screening and extraction of partner messages (cloud zone)

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
