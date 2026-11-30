# exchange-relay

Cloud side of the zone exchange.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Exchange queues; Exchange store |
| Must not call | Model endpoints; Partner interfaces; Any local resource |
| Guidance | [Zone exchange](../../../docs/07-zone-exchange.md) |

## Responsibilities

- Receive local-to-cloud messages and apply them to the exchange store; expired requests are not applied
- Dispatch the cloud outbox to cloud-to-local queues
- Periodic reports of partner-side items, open or recently closed, with their transitions

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
