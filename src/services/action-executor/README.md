# action-executor

Performs qualified non-binding actions under the only identity that may call action interfaces.

| Item | Value |
| --- | --- |
| Zone | Local; optional instance in the cloud zone |
| May call | Its action request table, switches and run records (read), and the event stream (append) in the operational store; request, cancel and status interfaces of qualified non-binding actions |
| Must not call | Commit interfaces; any other write to a system of record |
| Guidance | [Non-binding actions](../../../docs/05-decision-and-action-protocol.md#55-non-binding-actions) |

## Responsibilities

- Request, cancel and status by idempotency key, with a fixed expiry time
- Checks of the R3 switch, cancellations, the expiry time and the limits at dispatch
- Resolution of outcome unknown by status query; a resend only with the same key
- Final cancellation of actions that are no longer needed

The worker claims requests, enforces R3 switches and limits, and uses the table-backed
sample adapter. Its effects are committed through a separate connection from executor
state changes. The worker interval is configured with `ACTION_EXECUTOR_INTERVAL_SECONDS`;
decision types are loaded from `DECISION_TYPES_DIRECTORY`.

The service exposes only the shared `/healthz` and `/readyz` routes. Readiness opens a
database connection when `DATABASE_CONNECTION_STRING` is configured.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
