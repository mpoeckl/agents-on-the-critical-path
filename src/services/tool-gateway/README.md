# tool-gateway

Policy enforcement point for agent tools and home of the deterministic services.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Connector host read APIs; Retrieval index; Embedding model endpoint for retrieval; Calculation engines on scenario copies |
| Must not call | Action and commit interfaces; Exchange queues |
| Guidance | [Tools and the tool gateway](../../../docs/04-agent-and-rules-framework.md#46-tools-and-the-tool-gateway) |

## Responsibilities

- Manifest, argument, scope, budget and data class checks for every tool call
- Rule sets, ranking and calculation adapters
- Retrieval with the access filter before the search

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
