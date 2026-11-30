# ADR-0002: The local zone opens every connection

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P03, P09, P13 |

## Context

The zones must exchange messages in both directions: partner messages and action reports flow from the cloud zone to the local zone; released reference data, requests to partners and decision outcomes flow from the local zone to the cloud zone. Security guidance for critical facilities expects essential connections to be established from the zone with the higher security level. A link between the zones can fail for hours.

## Decision

- The local zone opens every connection to the cloud zone. No component of the cloud zone can open a connection into the local zone.
- The zones exchange messages through **Azure Service Bus Premium** queues in the cloud zone, reached through a private endpoint over private connectivity (ExpressRoute private peering or a VPN).
- The boundary gateway in the local zone sends to queues for outbound message types and receives from queues for inbound message types.
- One queue per message type and direction, with duplicate detection, sessions where order matters, and dead-letter queues.
- Each zone commits its own transaction; no transaction spans the zones. An outbox in each zone and idempotent receivers give at-least-once delivery without duplicate effects.

## Consequences

- There is no listener in the local zone that the cloud zone can reach.
- Delivery is asynchronous. Messages wait in the outbox or in the queue while the link is down and resume afterwards.
- The local zone needs an identity that Service Bus accepts ([ADR-0013](ADR-0013-local-workload-identity.md)).
- Service Bus Premium is billed per messaging unit and day, also in test environments.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Synchronous API calls from the cloud zone to the local zone | Creates an inbound path into the protected zone |
| Synchronous API calls from the local zone to cloud APIs | Possible for some reads, but couples the zones in time and needs its own retry and reconciliation logic |
| Azure Event Hubs or Azure Event Grid | Service Bus queues combine duplicate detection, sessions for ordering, peek-lock settlement and dead-letter queues, which the exchange relies on. Event Hubs is a partitioned stream without per-message settlement; Event Grid is designed for event distribution rather than durable command and report queues |
| Service Bus Standard | No private endpoints |

---

Reviewed and curated with the help of AI.
