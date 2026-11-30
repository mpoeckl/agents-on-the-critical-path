# decision-service

Holds the authoritative state of every decision and offers the Decision API and its event stream.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Operational store and decision log; outbox and action request table; read APIs of connector-host and rule evaluation of tool-gateway for the re-check and the read-back, under its own identity |
| Must not call | Systems of record; Exchange queues; Model endpoints |
| Guidance | [Decision and action protocol](../../../docs/05-decision-and-action-protocol.md) |

## Responsibilities

- Decision API for client applications (cases, decisions, approvals, hand-offs, reconciliation, evidence, decision log, legal holds)
- Decision protocol: version binding, routing, segregation of duties, supersession, expiry, re-check, hand-off, reconciliation
- Run registration: run records and signed run tokens for `workflow-host` and `evaluation-runner`
- Labels of generated content from every input of its run; audit exports with scope, as-of time, chain heads and ledger anchor
- Event stream for client applications; notification requests through the outbox

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
