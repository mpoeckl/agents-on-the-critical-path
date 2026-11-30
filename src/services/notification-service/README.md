# notification-service

Tells a person that a decision waits, with a link and no content.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Notification requests in the exchange store; Microsoft Graph send permissions |
| Must not call | Mailbox content; Decision content |
| Guidance | [Building blocks](../../../docs/03-logical-architecture.md#34-building-blocks) |

## Responsibilities

- Notification requests from the local zone
- Teams activity feed notifications and e-mail through Microsoft Graph, containing a link only

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
