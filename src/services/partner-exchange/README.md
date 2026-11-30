# partner-exchange

Backend of the partner API and the partner mailbox intake, partitioned per partner.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Exchange store partitions; Partner mailbox |
| Must not call | Exchange queues; Model endpoints; Other mailboxes |
| Guidance | [Partner API](../../../docs/10-api-reference.md#106-partner-api-cloud-zone) |

## Responsibilities

- Structured partner messages through API Management
- Partner mailbox intake limited to that mailbox
- Partner view of requests and responses
- Partner partition derived from the validated token or the guest's group, never from the request

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
