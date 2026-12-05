# exchange-relay

Cloud side of the zone exchange.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Receive from `l2c` queues; send to `c2l` queues; exchange store |
| Must not call | Model endpoints; Partner interfaces; Any local resource |
| Guidance | [Zone exchange](../../../docs/07-zone-exchange.md) |

## Responsibilities

- Receive local-to-cloud messages and apply them to the exchange store; expired requests are not applied
- Dispatch the cloud outbox to cloud-to-local queues
- Periodic reports of partner-side items, open or recently closed, with their transitions

## Configuration and operation

With no relay settings, the service exposes only `/healthz` and `/readyz` and
starts no workers. A configured relay requires:

- `DATABASE_CONNECTION_STRING` for the cloud exchange store, using Microsoft Entra
  authentication, and optionally `DATABASE_LOGIN_TIMEOUT_SECONDS` as a positive integer
  (default `5`).
- `SERVICEBUS_NAMESPACE` and `EXCHANGE_CLIENT_ID` for the cloud managed identity.
  Tier 0 may instead use `SERVICEBUS_CONNECTION_STRING` for the Service Bus emulator;
  the transport rejects non-emulator connection strings.
- Optionally `CONFIG_DIRECTORY` (default `config`, containing
  `exchange/message-types.yaml`) and `CONTRACTS_DIRECTORY` (default `contracts`),
  resolved relative to the working directory.
- Optionally `RECEIVE_INTERVAL_SECONDS`, `APPLY_INTERVAL_SECONDS` and
  `DISPATCH_INTERVAL_SECONDS`, each a finite positive number, defaulting to `2`.
- Optionally `EXPIRY_INTERVAL_SECONDS` (default `60`) and
  `PERIODIC_REPORT_INTERVAL_SECONDS` (default `3600`), both finite positive numbers.
- Optionally `RECONCILIATION_HORIZON_DAYS` (default `14`), a non-negative integer.

Partial or invalid settings make readiness fail and do not start workers. Readiness
also checks the configured database. Liveness remains independent of dependencies.
Keep credentials out of configuration and logs.

The receive loop runs a pass for each distinct local-to-cloud queue in the validated
catalogue. The apply loop drains available inbox entries, including expiry handling,
before waiting. The dispatch loop sends cloud outbox entries using the database lease
and a unique instance holder. The expiry loop records and reports each overdue partner request in one transaction.
The periodic-report loop sends each open request and each request closed within the
reconciliation horizon with all of its transitions. Each loop retries after its interval
on a pass failure; logs contain only the operation and exception class. Separate cloud transports avoid
concurrent use of one Service Bus client. Shutdown waits for in-flight work, releases
the instance's dispatcher lease and closes both transports.
If a receive pass fails, the relay closes its receive transport before creating
another, so unsettled messages are not bypassed by a cached receiver. If closing
fails, receipt stops and readiness fails rather than risking out-of-order work.
Receive refusals emit content-free security signals and inbox dead letters emit
content-free operations alerts. The telemetry allowlist registers the fixed body,
event types and outcome codes; a failed cloud dispatch is logged by error class.

The relay receives from `l2c` queues and sends to `c2l` queues. It has no local-zone
credentials, routes or network connection; only the local zone opens connections across
the boundary. The local boundary gateway performs outbound release checks. The relay
does not apply local release contracts to cloud outbox messages.

## Verification

The Tier 0 exchange acceptance tests in section 15.7 cover refusal, deduplication,
recovery, dead-lettering and expiry with the emulator and SQL Server. Tier A site tests
cover the private network, disconnection and end-to-end delivery. The periodic report
of open and recently closed requests recovers final reports that did not reach the local
zone; the boundary gateway applies only transitions it has not already recorded.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
