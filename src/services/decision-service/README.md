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

## Starting the skeleton

Run `uv run --package decision-service python -m decision_service` from the repository
root. `PORT` sets the listening port (default `8000`). `/healthz` reports process
health and `/readyz` checks the database when `DATABASE_CONNECTION_STRING` is set;
there is no default connection string. Supply it securely through the environment
and use an identity-based database connection. The Decision API router is empty.
`DATABASE_LOGIN_TIMEOUT_SECONDS` sets the positive login timeout in seconds
(default `5`); invalid values cause the readiness check to fail.

Telemetry uses `DEPLOYMENT_ENVIRONMENT` (default `development`), `DEPLOYMENT_ZONE`
(default `local`), `OTEL_EXPORTER_OTLP_ENDPOINT` (default `http://localhost:4318`)
and `TELEMETRY_ALLOWLIST_PATH` (default `config/telemetry/allowlist.yaml`).
The collector is the only telemetry exporter.
`PROBLEM_BASE_URI` optionally changes the base URI for problem types.

---

Reviewed and curated with the help of AI.
