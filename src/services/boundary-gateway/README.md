# boundary-gateway

The only path between the zones; opens every connection to the exchange queues.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Send to `l2c` queues; receive from `c2l` queues; outbox and inbox tables; partner-request state from cloud reports; released references (read); decision log (append, its event types) |
| Must not call | Any other Azure resource; Local resources other than its tables and the decision log |
| Guidance | [Zone exchange](../../../docs/07-zone-exchange.md) |

## Responsibilities

- Outbox dispatch with schema validation, a separate release check against the released references, and expiry of requests
- Receive with envelope and schema validation and an inbox with processing status
- Reports of cloud transitions appended to the decision log once, as reports of the cloud zone

Audit records identify this unit's actions as `workload`, while reported partner
transitions retain the partner's `system` actor ([section 6.3](../../../docs/06-decision-log-and-observability.md#63-audit-records)).

## Passes and ordering

The gateway runs three independent workers:

- Dispatch sends the local outbox with schema validation and release contracts,
  using a database dispatcher lease and an instance holder `boundary-gateway-<uuid>`.
  Ordering is per session, not across queues or sessions. The last dispatch pass
  stores its oldest pending age in `app.state.oldest_pending_seconds`.
- Receipt visits every cloud-to-local queue in the catalogue, taking the next
  available session where sessions are enabled. It commits the labelled inbox
  entry, evidence and audit record before completing the message. A crash between
  commit and completion therefore produces a duplicate, not a second effect.
- Report processing drains available cloud reports, then calls `mark_unmatched`
  once per pass. Requests still unmatched beyond the configured horizon become
  `action.unknown`. The framework appends reported transitions once, with their
  original actor and time. The sample `partner-report` type carries these action
  transitions and periodic state, not candidate content. The workflow host, not
  this worker, validates candidate entries through its tool gateway and opens
  cases. Candidate intake can pause while the gateway continues receiving into
  the inbox.

Inbox effects, audit records and final status commit together, fenced on
`received`. Failed processing retries with back-off; the configured attempt limit
ends in `dead-lettered` with `exchange.dead-lettered`. Session entries are processed
in receipt order. There is no ordering guarantee between the independent workers.

Receipt and dispatch have separate transports. After a receive failure the gateway
closes the receive transport before replacing it, so an unsettled message is not
bypassed by a cached receiver. If closing fails, receipt stops and readiness fails.
Shutdown waits for in-flight work, releases this instance's dispatcher lease and
closes both transports.

## Settings and readiness

With no gateway settings, `create()` starts no workers and exposes `/healthz` and
`/readyz`. Partial or invalid configuration fails readiness without starting
workers. Readiness checks configuration and the configured local database;
liveness is independent of dependencies.

| Setting | Meaning and default |
| --- | --- |
| `DATABASE_CONNECTION_STRING` | Local database, under the gateway's dedicated login |
| `DATABASE_LOGIN_TIMEOUT_SECONDS` | Positive integer, default `5` |
| `SERVICEBUS_NAMESPACE` | Private Service Bus namespace |
| `CONFIG_DIRECTORY` | Configuration root, default `config`; loads `exchange/message-types.yaml` and `release-contracts/` |
| `CONTRACTS_DIRECTORY` | Schema root, default `contracts` |
| `DISPATCH_INTERVAL_SECONDS` | Finite positive interval, default `1` |
| `RECEIVE_INTERVAL_SECONDS` | Finite positive interval, default `2` |
| `REPORT_INTERVAL_SECONDS` | Finite positive interval, default `2` |
| `FUTURE_TOLERANCE_SECONDS` | Non-negative integer, default `300` |
| `EXCHANGE_EVIDENCE_DAYS` | Non-negative integer, default `30` |
| `MAX_PROCESSING_ATTEMPTS` | Positive integer, default `5` |
| `UNMATCHED_HORIZON_DAYS` | Non-negative integer, default `14` |

Directories resolve relative to the working directory. Tier 0 uses
`SERVICEBUS_CONNECTION_STRING` only for the Service Bus emulator; non-emulator
connection strings are refused. The gateway reads no cloud database setting.

## Credential modes

`EXCHANGE_CREDENTIAL=certificate` is the default and the production baseline of
[ADR-0013](../../../docs/adr/ADR-0013-local-workload-identity.md). Set
`EXCHANGE_TENANT_ID`, `EXCHANGE_CLIENT_ID` and `EXCHANGE_CERTIFICATE_PATH`. The
certificate comes from the operator's PKI and secret store and is mounted into
the gateway, never committed to configuration.

On a test site that cannot register applications, section 12.5 permits
`EXCHANGE_CREDENTIAL=workload-identity`. Set `EXCHANGE_TENANT_ID`,
`EXCHANGE_CLIENT_ID` and `AZURE_FEDERATED_TOKEN_FILE`, the token file mounted by
the workload identity webhook. This does not change the production baseline or
enable workload identity for other local workloads. Unknown modes and missing
settings of the selected mode fail readiness without logging their values.
The cloud relay retains its managed identity.

## Refusals and outages

An outbound boundary refusal stays in the outbox with its refusal code and blocks
only its own session. Platform operations close it through `outbox.close` with a
recorded reason. A refused inbound message is dead-lettered on its queue with the
outcome code as its reason. Its content stays only in that dead-letter queue for
platform operations; refusal evidence and logs contain no message content.
A duplicate is completed without effect and recorded as `exchange.duplicate`.
Each refusal appends its audit record and emits the content-free security signal
with the event type and outcome code only. Inbox dead letters emit a content-free
operations alert with the event type only.

When the link, private endpoint or token renewal is unavailable, the failed pass
logs only its operation and error class and retries after its interval. Outbound
messages wait in the outbox, cloud messages wait on their queues, and local
decisions continue. Shutdown neither abandons in-flight database work nor closes
a transport while its worker is using it.

## Verification

Tier 0 tests use SQL Server and the Service Bus emulator. They cover candidate
receipt and labelled case provenance, a crash after the receipt with duplicate
redelivery and one case effect, five failed validation attempts ending in an inbox
dead letter, content-free refusal logging, configuration loading and health routes.
Unit tests cover certificate and workload identity selection and invalid identity
settings. Tests call filtered pass functions rather than waiting for workers.

M6 and M7 test the site deployment, certificate credential where an application
can be registered (otherwise workload identity), private network, network policies,
kill switch, link interruption and end-to-end delivery. Tier 0 does not establish
those infrastructure or identity guarantees.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
