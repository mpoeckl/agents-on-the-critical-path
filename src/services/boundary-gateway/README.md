# boundary-gateway

The only path between the zones; opens every connection to the exchange queues.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Send to local-to-cloud queues; Receive from cloud-to-local queues; Outbox and inbox tables; Released references (read); Decision log (append, its event types) |
| Must not call | Any other Azure resource; Local resources other than its tables and the decision log |
| Guidance | [Zone exchange](../../../docs/07-zone-exchange.md) |

## Responsibilities

- Outbox dispatch with schema validation, a separate release check against the released references, and expiry of requests
- Receive with envelope and schema validation and an inbox with processing status
- Reports of cloud transitions appended to the decision log once, as reports of the cloud zone

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
