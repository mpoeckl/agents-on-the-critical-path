# boundary-gateway

The only path between the zones; opens every connection to the exchange queues.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Send to local-to-cloud queues; Receive from cloud-to-local queues; Outbox and inbox tables |
| Must not call | Any other Azure or local resource |
| Guidance | [Zone exchange](../../../docs/07-zone-exchange.md) |

## Responsibilities

- Outbox dispatch with schema validation and a separate release check
- Receive with envelope and schema validation and an inbox
- Reports of cloud transitions appended to the decision log once

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
