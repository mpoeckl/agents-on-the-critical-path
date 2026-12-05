# Framework packages

The `critical-path-framework` distribution provides the `critical_path` import package.
The initial skeleton contains `core`, `decision_log`, `telemetry`, `security` and `service`.
Milestone M3 adds `rules`, `exchange` and the standard workflow, and extends
`decisions` and `connectors`. M4 completes `agents` with bounded agent execution and
adds `models`. M5 completes `exchange` and adds cloud intake support. Their
responsibilities and the packages planned for later milestones
are listed in [section 15.4](../../docs/15-implementation-plan.md#154-framework-packages).

From the repository root, install the workspace and run its checks:

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy src/framework
uv run pytest -m "not integration"
```

Alternatively, run `bash scripts/ci.sh` for the same checks. The diagram generation
scripts in `tools/diagrams` are excluded from Ruff checks. Workspace members are listed
explicitly in the root `pyproject.toml`: the work package that creates a deployment unit
in `src/services` adds its folder to `members`.

## HTTP services

`critical_path.service.create_app` mounts supplied routers under `/api/v1` and
provides unauthenticated health and readiness endpoints. Readiness takes named
checks and answers ready only when every check passes; when readiness fails, and
again when the set of failing checks changes, it logs a `Readiness failed:` line
with the check names and the error class of a check that raised, never an exception
message. Routes must declare `require_user`, `require_roles` or `require_service`
dependencies as appropriate; there is no implicit authorisation for supplied
routers. Register each reviewed route template and its HTTP span name in
`config/telemetry/allowlist.yaml` when adding a route, or the telemetry filter
replaces or drops them.

## Telemetry

The collector configuration is generated from the same allowlist as the service
filter. After changing the allowlist, run:

```bash
uv run python -m critical_path.telemetry.collector --allowlist config/telemetry/allowlist.yaml --output config/telemetry/collector.yaml
```

Add `--check` to check the committed file without changing it. Patterns use a
conservative subset of Python and Go RE2 syntax. The collector removes span links
because its transform processor cannot filter individual links.

Each zone supplies a second collector configuration. It defines only
`service.extensions`, extensions, processors and exporters, and the
`traces/export`, `logs/export` and `metrics/export` pipelines. These pipelines
receive from `forward/traces-export`, `forward/logs-export` and
`forward/metrics-export`, respectively. A zone may also configure
`receivers.otlp.protocols.http.tls`. It must not redefine any other generated
component. `check_zone_file` checks this contract.

Run `python -m critical_path.telemetry.canary` to probe both the service filter
and collector. The probe requires `DEPLOYMENT_ENVIRONMENT` to be exactly
`tier-a` or `inner-loop`; it accepts `OTEL_EXPORTER_OTLP_ENDPOINT`,
`TELEMETRY_ALLOWLIST_PATH`, `DEPLOYMENT_ZONE`, and optional canary token and run
identifiers through `CANARY_TOKEN`, `CANARY_LIBRARY_RUN_ID` and
`CANARY_RAW_RUN_ID`. The token is printed to standard output and error for
console collection checks. It is generated when `CANARY_TOKEN` is not supplied.

## Configuration

`critical_path.core.configuration` loads configuration YAML with strict parsing
and content-free errors, so configuration failures do not expose file contents.

## Decision log

`critical_path.decision_log` provides the section 6.3 audit record model, chain
calculation and record hash, the section 6.4 local event catalogue, and `AuditWriter`.
Use `AuditWriter.append(cursor, draft)` inside the same open database transaction as
the state change. It obtains a locked chain head and calls the database append
procedure. Commit or roll back the caller's transaction; retry a `chain-conflict`
with a new transaction so the writer reads the new head.

The append procedures enforce the local writer catalogue, chain rule, actor
restrictions and database principal mapping. Deployment-unit database roles can
execute the procedures but cannot access the ledger tables directly. `mssql-python`
remains a development dependency; framework code depends only on the DB-API cursor
interface.

Deployment units record actions on their own behalf as `workload`; external systems
are `system` ([section 6.3](../../docs/06-decision-log-and-observability.md#63-audit-records)).

Use `critical_path.core.migrations.apply_migrations(connection, directory)` to apply
the forward-only SQL scripts in a dedicated database connection.

Call `actors.reference_for` in every person-action audit transaction, not only
the first: its mapping lock serialises the action with erasure. `AuditWriter`
accepts raw person references and does not enforce this prerequisite.
`actors.resolve` reads the mapping and
`actors.erase` removes it and appends the erasure record. The Decision API is
responsible for authorisation and recording auditor resolutions.

`evidence.put` stores canonical JSON with a random salt and returns its salted
hash. `evidence.get` verifies that hash before returning an `EvidenceItem`;
missing items return `None` and corrupt content raises `evidence-corrupt`. The
caller must enforce access attributes and must not reuse a hash outside its
recorded case and decision type. When a later decision of the same case and
type reuses an item, call `evidence.extend_retention` in the same transaction:
it extends the deadline if necessary and never shortens it. Other cases and
types store their own copy. The caller is responsible for respecting this scope
and extending the deadline before reuse.

`access.evidence_visible` checks the caller's clearance, restrictions and
organisational unit against the evidence's current access attributes.
`access.proposal_for_caller`, `handoff_for_caller` and
`reconciliation_candidates_for_caller` withhold inaccessible labelled or cited
content rather than exposing it (sections 4.13 and 10.1).

`holds.set_hold` and `holds.release_hold` change case or unversioned decision-type
holds and append their audit records.
Hold records identify the generated hold ID in `subjectRef` and identify their
scope in `caseId` or the unversioned `versions.decisionType`.

All cursor-based helpers require an open transaction with autocommit disabled.
The caller commits the state change and audit record together, or rolls back the
entire transaction on any failure, including an audit append failure. Only the
retention job may call `evidence.delete_due`: use a dedicated connection with
autocommit disabled. It owns the connection's transactions, including rolling
back its initial due-item query, and commits each deletion with its audit record.
It rechecks holds and retention at deletion time and rolls back a failed item.
Deletion records use the case chain when the item has a case, and the same
correlation ID for all deletions in a run.
The retention job must supply a trusted current time: the database compares the
retention deadline with that time and does not independently read a clock.
Known database refusals 51010 to 51015 become content-free errors; other database
errors propagate unchanged and must not be logged with their messages.

## Decisions

`critical_path.decisions` implements case and decision transactions, proposal
versioning, approval routing, run registration and the hand-off protocol. Case
triggers bind a case to its inbox source and message, and copy the inbox label;
run opening records that label and refuses unlabelled runs. Configuration releases
record the versions and applicability of released decision types, workflows and
rule sets. Run requests are taken once by `runs.open_run`; the returned signed run token binds
the run to its case, decision type, workflow, agent and access scope. Token
renewal is limited to open runs without a submitted outcome or proposal. Proposal
submission records dependency versions and the run's access scope for later
re-checks. Supersession records a new run request and invalidates a hand-off in
the same transaction.

After approval, `recheck.recheck_and_hand_off` reads the recorded dependencies
through `ConnectorClient` under the original run scope and re-evaluates the
released rules before issuing a hand-off. `readback.poll_due` records connector
commit evidence and classifies it through `reconciliation.classify`; only a
commit shown as approved closes without a person. Person commands for reasons,
dispositions and confirmations are in `reconciliation_commands`, and
`closures.close_case_handled_outside` handles externally completed cases.
Decision audit events are appended in the same transaction as their state
change. `events.assign_positions` assigns monotonically increasing stream
positions to committed events; clients resume with `events.read_after`, and
purging advances the cursor-expiry watermark.

## Rules

`critical_path.rules` provides the rule result model, labelled facts and accepted
sources, generic building blocks, deterministic ranking and released rule-set
loading. Each result preserves its rule outcome, reason and supporting facts;
unknown or insufficient facts remain `not_assessed` rather than becoming a pass.
Rule-set releases bind the implementation and metadata to an immutable
identifier and version.

## Exchange

`critical_path.exchange.catalogue` loads the allowlisted message types and their
schemas. `envelope` builds and validates the bounded CloudEvents profile. Release
contracts select fields, constrain values and bind opaque references to their
recipient; `release.check_release` enforces those contracts and per-recipient
volume limits before a local producer commits its outbox entry.

`outbox` couples production and release-refusal records to the caller's transaction.
`dispatcher` leases and sends due entries in session order, and records expiry,
refusal and delivery outcomes. `servicebus` provides the asynchronous transport
adapter with certificate or workload-identity credentials for the local zone,
managed identity for the cloud zone, and the development emulator mode for Tier 0.
`inbox` and `receiver` persist validated receipts before settling queue messages,
discard unchanged duplicates, refuse changed content and dead-letter exhausted
processing attempts. `reports` applies cloud transitions and recovers lost final
reports from periodic reports.

`critical_path.exchange.inbox` receives messages with their source, label, session
and processing state. A claim takes the oldest due entry of a session under a
renewable lease, so that the entries of a session are processed in order; the
completion is fenced on the received state in the transaction of its effect; failed
entries are retried with back-off and dead-lettered after the attempt limit rather
than silently discarded.

The cloud intake in `critical_path.agents.cloud_intake` screens each partner
message before calling the `hello-intake` agent, holds detected or invalid
messages, and emits a candidate event only after extraction succeeds. Refusals and
screening holds use `critical_path.telemetry.logging.security_signal`; it emits
only the fixed `cp.event` body, event type and outcome through the global
OpenTelemetry logger provider.

## Agents

`critical_path.agents` defines released workflows, including the optional
non-binding action binding, and provides clients for the tool gateway and run
registration. The standard workflow runs on Microsoft Agent Framework with
checkpoint storage and guarded resumption, executes and records each step, and
supports candidate intake and signal intake. Run outcomes and traces are stored
with checkpoint cleanup in the outcome transaction.

Agent specifications bind one model role, prompt version, output schemas,
budgets, access scope and tools. Tool manifests assign tool categories to each
decision right and the loader refuses tools outside those rights. Prompt assembly
keeps instructions separate from delimited data. `agent_step` enforces wall-clock,
round, token and tool-call budgets and validates nominations before rules rank
them. As specified in [section 4.12](../../docs/04-agent-and-rules-framework.md#412-budgets-and-stop-conditions),
responses containing only repeated tool calls end exploration, while repeats alongside
new calls receive a result without another gateway call or tool-call charge.
`explanation` checks cited source versions and verifies rendered numbers
against provider values. Agent ports keep model, tool, switch, event and proposal
operations behind the workflow; an agent failure either uses the configured
rules-only fallback or escalates.

## Models

`critical_path.models` loads zone- and environment-specific model roles and
client profiles, and the reviewed model register records model versions,
provenance and deployment references. `create_chat_model` and
`create_embedding_model` construct bounded OpenAI-compatible clients with
timeouts, retries disabled in the SDK, token usage and configured cost estimates.
Every request emits a content-free `cp.model.call` span with the role, reported
model, token count, estimated cost, duration and outcome code. Prompts, messages,
tool arguments and outputs are not span attributes. Client failures use content-free
codes such as `model-unavailable`, `model-timeout`, `model-refused`,
`model-rejected` and `output-truncated`.

## Connectors

`critical_path.connectors` defines typed queries, source records, versioned
change batches and committed-change evidence. `ConnectorClient` provides the
HTTPS service client for reads, change-feed polling, read-back and reference
validation. Reads always carry the supplied `AccessScope`; the connector host
validates the service token and enforces that scope. Read-back matching uses
either a hand-off reference or an object and time window, never proposed values.
Each change carries the label of the changed record and, for the commit of a
hand-off, its reference; a batch ends with an opaque position, and consumers receive
a whole batch before they store that position.

`digests.generate_digest(cursor)` returns a database ledger digest. Store each
digest outside the database through the `DigestStore` interface: `FileDigestStore`
writes each digest once to a file named by its block ID and serves the inner loop
and tests, while deployed environments use write-once storage (section 6.3).
`verification.verify(cursor, digest_store, clock)` verifies the ledger against the
stored digests, checks every chain and compares the login that wrote each record
with the units assigned to its event type. It returns a content-free
`VerificationResult` whose failure codes include `chain-gap`, `invalid-writer` and
`snapshot-isolation-off`. Run it on an autocommit connection of a principal in the
`log-verifier` role: SQL Server cannot verify the ledger inside a user transaction
and requires snapshot isolation ([database README](../../db/README.md)).
`verification.store_result` persists a result and `latest_result` retrieves the
latest stored result for the Decision API and audit exports.

`python -m critical_path.decision_log.verification_job` generates a digest, stores
it in `DIGEST_STORE_DIRECTORY`, verifies all stored digests, chains and writers,
and stores the result using `DATABASE_CONNECTION_STRING` on an autocommit
connection. It prints one JSON line with `verification`, `passed`, `records`,
`chains`, `digests` and `failureCodes`, and exits with status 0 only on success.
If a digest for the same block is already stored, the runner keeps that file when
all fields except `digest_time` match. SQL Server returns a new `digest_time`
even for an unchanged block, as described by the
[digest generation procedure](https://learn.microsoft.com/en-us/sql/relational-databases/system-stored-procedures/sys-sp-generate-database-ledger-digest-transact-sql?view=sql-server-ver17).
Any other difference is reported as `ledger-digest-conflict`.
If the database connection cannot be opened, it prints the error code
`database-unavailable`; other failures that prevent storing a result print
`verification-unavailable`. Neither output includes database messages or chain
identifiers. The decision-service CronJob runs this verification hourly. Its
persistent claim must be backed by write-once storage in an adopted deployment.
All runs share the claim: the CronJob forbids concurrent scheduled runs, and the
on-demand run waits up to 300 seconds for an active CronJob job before starting.

`export.export_bundle(cursor, scope, as_of, signer, digest_store, verification)`
exports one scope, identified by `caseId`, `decisionId`, `actionId` or
`correlationId`, as of a stated time (section 6.8). Each chain in the bundle is a
complete prefix up to that time; the ledger anchor names the latest stored digest
and lists the records it does not yet cover. The bundle is signed through the
`Signer` interface: `Ed25519Signer` holds a local key for the inner loop and tests,
and deployed environments provide a signer whose key only the export function can
use. `export.verify_bundle(bundle, public_key)` checks the signature and the chains
and returns failure codes.

## Actions

`critical_path.actions` implements the non-binding action states and transitions
of section 5.5. `request_action` records a run and option's action request and
audit event in the caller's transaction, reusing the request on retry.
`DecisionActionCancellations` records cancellations for decisions, versions,
cases and decision types in the decision transaction. `retry.retry_delay_seconds`
provides capped exponential back-off with jitter for action retries (section 5.7).

---

Reviewed and curated with the help of AI.
