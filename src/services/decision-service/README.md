# decision-service

Holds the authoritative state of every decision and offers the Decision API and its event stream.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Operational store and decision log; outbox and action request table; read APIs of connector-host and rule evaluation of tool-gateway for the re-check and the read-back, under its own identity |
| Must not call | Systems of record; Exchange queues; Model endpoints |
| Guidance | [Decision and action protocol](../../../docs/05-decision-and-action-protocol.md) |

## Responsibilities

- Decision API for client applications (cases, decisions, approvals, hand-offs, reconciliation, evidence, decision log, legal holds)
- Decision protocol: version binding, routing, segregation of duties, supersession, expiry, re-check, hand-off, reconciliation
- Run registration: run records and signed run tokens for `workflow-host` and `evaluation-runner`
- Labels of generated content from every input of its run; audit exports with scope, as-of time, chain heads and ledger anchor
- Event stream for client applications; notification requests through the outbox

## Decision API

The user-facing Decision API includes decision listing, detail and proposal
version reads, approval, consent and rejection commands, person-scoped run
requests, run traces, evidence reads, audit record queries and exports,
verification results, actor reference resolution and erasure, and legal holds.
Commands require `If-Match` and an `Idempotency-Key` where specified. Proposal
versions withhold inaccessible elements, and evidence content is returned only
to callers with the required roles and current access scope.

Case action listings and action details are available to any API role within the
case's organisational unit. Action parameters are returned only to an auditor
or an approver or consent role of the run's decision-type version whose scope
satisfies the run's label. Before the executor takes a request, its state is
`Requested` with no transitions; afterwards the state is the state of the last
recorded transition returned in the response.

The API also exposes current hand-offs, reconciliation read-backs, reconciliation
reason, disposition and confirmation commands, and case closure as handled outside
the solution. Reconciliation commands require both `If-Match` and
`Idempotency-Key`; case closure requires an `Idempotency-Key` only.

| Method | Route |
| --- | --- |
| `GET` | `/api/v1/decisions` |
| `GET` | `/api/v1/decisions/{decisionId}` |
| `GET` | `/api/v1/decisions/{decisionId}/versions/{version}` |
| `GET` | `/api/v1/decisions/{decisionId}/handoff` |
| `GET` | `/api/v1/decisions/{decisionId}/reconciliation` |
| `GET` | `/api/v1/cases/{caseId}/actions` |
| `GET` | `/api/v1/actions/{actionId}` |
| `POST` | `/api/v1/decisions/{decisionId}/approvals` |
| `POST` | `/api/v1/decisions/{decisionId}/consents` |
| `POST` | `/api/v1/decisions/{decisionId}/rejections` |
| `POST` | `/api/v1/decisions/{decisionId}/reconciliation/reasons` |
| `POST` | `/api/v1/decisions/{decisionId}/reconciliation/dispositions` |
| `POST` | `/api/v1/decisions/{decisionId}/reconciliation/confirmations` |
| `POST` | `/api/v1/cases/{caseId}/runs` |
| `POST` | `/api/v1/cases/{caseId}/closures` |
| `GET` | `/api/v1/runs/{runId}/trace` |
| `GET` | `/api/v1/evidence/{hash}` |
| `GET` | `/api/v1/log/records` |
| `POST` | `/api/v1/log/exports` |
| `GET` | `/api/v1/log/exports/{exportId}` |
| `GET` | `/api/v1/log/verifications/latest` |
| `GET` | `/api/v1/log/actor-references/{actorRef}` |
| `DELETE` | `/api/v1/log/actor-references/{actorRef}?rule={rule}` |
| `POST` | `/api/v1/log/legal-holds` |
| `DELETE` | `/api/v1/log/legal-holds/{holdId}` |

## Decision API foundations

The Decision API provides scoped case and run reads, released decision type
configuration, emergency switches, agent and rule-set listings, and the SSE event
stream. User tokens supply organisational units and clearance. Internal run
registration accepts only `workflow-host` and `evaluation-runner` for opening,
renewing and submitting runs; only `workflow-host` can read open run requests.
`workflow-host` inserts a case trigger with its case ID, inbox source and message
ID. The database copies the label from the inbox entry, and run opening records
that label. A proposal submission for a run without any recorded input label is
refused with `refused:unlabelled-run`.

| Method | Internal route | Permission |
| --- | --- | --- |
| `POST` | `/internal/v1/runs` | `workflow-host`, `evaluation-runner` |
| `POST` | `/internal/v1/runs/{runId}/token` | `workflow-host`, `evaluation-runner` |
| `POST` | `/internal/v1/runs/{runId}/proposals` | `workflow-host`, `evaluation-runner` |
| `GET` | `/internal/v1/cases/{caseId}/run-requests` | `workflow-host` |
| `POST` | `/internal/v1/object-changes` | `workflow-host` (`objects.report`) |
| `POST` | `/internal/v1/source-changes` | `tool-gateway` (`sources.report`) |

`/internal/v1/object-changes` accepts `{"objects":{"<object ID>":"<version>"}}`
and `/internal/v1/source-changes` accepts `{"sources":{"<source ID>":"<current version>"}}`,
with `null` for a withdrawn source. Both
return `{"superseded":<count>}`. Reports are idempotent and do not require an
`Idempotency-Key`.

`CONFIG_DIRECTORY` selects the configuration root (default `config`), including
`decision-types`, `rule-sets` and `workflows`. `DECISION_TYPES_DIRECTORY` can
override the decision-type directory, and `CONTRACTS_DIRECTORY` selects the local
contracts (default `contracts`). `RUN_TOKEN_PRIVATE_KEY_FILE`, `RUN_TOKEN_ENVIRONMENT`
and `RUN_TOKEN_KEY_ID` configure the local run-token signing key.
`RUN_TOKEN_LIFETIME_SECONDS` sets the run-token lifetime from 1 to 600 seconds
(default `600`). User token validation uses `ENTRA_TENANT_ID`, `USER_TOKEN_ISSUER` and
`USER_TOKEN_AUDIENCE`. On a test site with `DEPLOYMENT_ENVIRONMENT=tier-a`,
`USER_TOKEN_JWKS_FILE` selects a local JWKS file instead of the tenant key source.
The service refuses to start if this setting is present in any other environment
or together with `ENTRA_TENANT_ID`. User tokens are refused while the file is
missing. Internal token validation uses
`SERVICE_TOKEN_AUDIENCE` and `SERVICE_ACCOUNT_UNITS`, a JSON object mapping
fully qualified Kubernetes service-account names to deployment units.

Set `NOTIFICATIONS_ENABLED=true` to create a notification request when a
decision is queued. It carries the approver role, the decision ID and the
deadline, which is also its expiry. The notification service composes the link
from its own configuration; no decision content or link is sent. A refused
request leaves the decision queued without a notification and is recorded as
`release.refused`. Invalid exchange or release configuration prevents readiness
and proposal submission until the service is restarted with valid configuration.

Background passes run event sequencing, decision expiry, hand-off expiry,
read-back and, when a rule evaluator is configured, decision re-check and
hand-off. The background passes use the decision types loaded at start.
`RECHECK_INTERVAL_SECONDS` (default `10`),
`HANDOFF_EXPIRY_INTERVAL_SECONDS` (default `30`) and
`READBACK_INTERVAL_SECONDS` (default `30`) set the protocol pass intervals.
`CONNECTOR_HOST_URL` and `CONNECTOR_HOST_TOKEN_FILE` configure the connector
client used by re-check and read-back; `CONNECTOR_HOST_CA_FILE` optionally
specifies its CA file. `TOOL_GATEWAY_URL` and `TOOL_GATEWAY_TOKEN_FILE`
configure rule evaluation; `TOOL_GATEWAY_CA_FILE` optionally specifies its CA
file. Both service URLs must use HTTPS. Without both connector settings,
read-back and re-check do not run; without both tool-gateway settings, re-check
does not run. These settings do not affect readiness. An accepted deviation
requires both clients to read current data and evaluate the committed values;
other dispositions do not. Successful idempotent replays do not repeat those
calls.

At startup the service records each decision-type, rule-set and workflow
release once as `config.released`, with a hash of its content and its
`appliesTo` value. A release applies to `new-proposals` by default; when it
applies to `open-decisions`, the same transaction supersedes current open
versions that use an earlier version of that artefact and requests recalculation.
If an in-flight run submits an earlier version after an `open-decisions`
release, its proposal is superseded and recalculated in the submission
transaction. A `new-proposals` release does not supersede that proposal.
Recorded content must not change under the same version. Keep rule-set versions
in configuration while an open decision or an in-flight run may need them for
its re-check.

The service starts without a database, configuration directory or run-token key.
Readiness remains false until the database, run-token key and valid released
configuration are available and the releases have been recorded. A changed
recorded release is refused and keeps the service unready. Configuration that
changes after startup also makes the service unready until it restarts and
records the new releases. The release pass is
retried before any other background passes start. Background intervals are configured by
`EVENT_SEQUENCE_INTERVAL_SECONDS`, `DECISION_EXPIRY_INTERVAL_SECONDS` (default
`30` seconds), `AUDIT_EXPORT_INTERVAL_SECONDS` (default `5` seconds) and
`PURGE_INTERVAL_SECONDS`; event retention uses `EVENT_RETENTION_DAYS`.
Audit exports use the latest stored verification result, `DIGEST_STORE_DIRECTORY`,
`AUDIT_EXPORT_KEY_FILE` and `AUDIT_EXPORT_KEY_ID`. Missing verification results,
signing keys or digest storage fail an export without affecting readiness.

Run `uv run --package decision-service python -m decision_service` from the repository
root. `PORT` sets the listening port (default `8000`). `/healthz` reports process
health and `/readyz` checks the database and released configuration. Set
`DATABASE_CONNECTION_STRING` securely and use an identity-based database
connection.
`DATABASE_LOGIN_TIMEOUT_SECONDS` sets the positive login timeout in seconds
(default `5`); invalid values cause the readiness check to fail.

Telemetry uses `DEPLOYMENT_ENVIRONMENT` (default `development`), `DEPLOYMENT_ZONE`
(default `local`), `OTEL_EXPORTER_OTLP_ENDPOINT` (default `http://localhost:4318`)
and `TELEMETRY_ALLOWLIST_PATH` (default `config/telemetry/allowlist.yaml`).
The collector is the only telemetry exporter.
`PROBLEM_BASE_URI` optionally changes the base URI for problem types.

Runs use the agent reference and budgets from the released workflow and agent
specification; run requests cannot supply an agent. The workflow host checks
the `agentStep` switch before each model call. Proposal versions of agent runs
record the agent and prompt versions, and the model version when a model call
contributed to the proposal.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
