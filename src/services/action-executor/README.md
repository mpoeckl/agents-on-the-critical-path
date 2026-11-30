# action-executor

Performs qualified non-binding actions under the only identity that may call action interfaces.

| Item | Value |
| --- | --- |
| Zone | Local; optional instance in the cloud zone |
| May call | Its action request table in the operational store; Action interfaces of qualified systems |
| Must not call | Commit interfaces; Any other write |
| Guidance | [Non-binding actions](../../../docs/05-decision-and-action-protocol.md#55-non-binding-actions) |

## Responsibilities

- Request, cancel and status by idempotency key, with a fixed expiry time
- Checks of the R3 switch, cancellations, the expiry time and the limits at dispatch
- Resolution of outcome unknown by status query; a resend only with the same key
- Final cancellation of actions that are no longer needed

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
