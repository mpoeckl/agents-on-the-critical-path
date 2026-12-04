# Database migrations

The local database migrations are in `local/`. The cloud zone receives its separate
migration set when that deployment unit is implemented.

Migrations use the `NNNN_name.sql` format and run in version order. Keep them forward
only, idempotent and compatible with the previous release. Never edit a migration
after it has been applied. Add a new migration for every schema change.

The runner records each file name, version and SHA-256 digest in
`dbo.schema_migration` in the same transaction as the migration. It refuses to run a
file whose recorded content has changed. Split SQL Server batches with a line
containing only `GO`.
The repository `.gitattributes` keeps SQL migration and shell-script line endings at
LF, so migration digests are consistent across platforms.

Local provisioning verifies the commit boundary after creating the workload users.
The provisioning identity impersonates each user and tries every interface in
`config/connectors/sample-commit-interfaces.yaml` inside a rolled-back transaction.
Every attempt must be refused for lack of permission. A permitted attempt, an
unexpected error or an invalid catalogue fails provisioning with `commit-boundary`.
The output gives only counts for each unit, not the statements or database messages.

The local provisioning specification names the catalogue relative to the configuration
directory, and the provisioning job mounts it there. The catalogue declares the
permitted schemas and lists parameterless, no-row update, insert and delete probes.
The provisioning ConfigMap contains a copy of the catalogue; keep it identical to
the configuration file when updating either.
Each statement must end in `WHERE 1 = 0`; provisioning accepts only a restricted
syntax with literal values and validates the whole catalogue before connecting.
Adopters maintain the known write and commit interfaces for their systems of record
and test interfaces outside the local data platform in their own connector tests.
The provisioning identity needs permission to impersonate the database users; workload
credentials are not used by this check.
Database user impersonation does not exercise server-level login privileges. Ensure
workload logins have no elevated server privileges independently of this check.

Ledger tables, append-only and updatable, are extended only with nullable columns;
their columns are never dropped or changed.

Create databases with `ALLOW_SNAPSHOT_ISOLATION ON`; SQL Server requires snapshot
isolation when verifying database ledger digests.
The `log-verifier` role may generate ledger digests and store verification results.
Where the database exposes `GENERATE LEDGER DIGEST`, migration `0028` grants it
to the role. SQL Server 2025 CU1 does not expose that permission; there, the
digest procedure is executable by the public role.

The local `ops` schema holds the operational store. The `decision-service` role can
read, insert and update its tables and may delete only decision events for retention.
The `workflow-host` role may read and insert cases and requesters, update only a
case's `updated_at`, insert run outcomes, trace steps and decision events, and read
switches. The `tool-gateway` role may read runs and insert run input labels. Other
roles have no operational-store permissions.

M3 adds the following operational-store permissions:

- `boundary-gateway` and `evaluation-runner` receive inbox entries. `workflow-host`
  claims and processes them, updates their final state and holds their leases.
- `workflow-host` inserts each case trigger with its case ID, source and message ID.
  The database trigger copies the data class and restrictions from the inbox entry;
  `decision-service` reads the recorded trigger.
- `tool-gateway` reads the run's case scope and recorded input labels. It appends
  the labels of its tool results in the same transaction as the result evidence.
- `workflow-host` reads and writes workflow cases and checkpoints, and reads,
  inserts and updates object watermarks and feed positions. `decision-service` records and reads
  configuration releases.
- `evaluation-runner` has its own role. It can write evaluation cases, inbox entries,
  case triggers, run outcomes, traces and decision events, and use the audit and
  evidence writer procedures. Its event types are registered in
  `log.event_type_writer`; the event-row trigger permits the role's assigned types.
  Migration `0020` adds the read of recorded run outcomes required for retries.
  Migration `0019` adds the tool gateway's read of recorded run labels.

M4 migrations `0021` to `0025` add the agent-specific rights:

- `0021` gives `tool-gateway` read, insert and update rights on `ops.run_budget_use`
  so tool calls and exhausted budgets remain bound to the run across token renewal.
- `0022` creates `retrieval.segment`, including source versions, segment order,
  access labels, text, embeddings and embedding-model name; `tool-gateway` owns
  segment reads, writes and removals.
- `0023` creates `retrieval.feed_position`; `tool-gateway` reads and advances the
  position only after indexing the complete change batch.
- `0024` lets `workflow-host` and `evaluation-runner` read their case triggers and
  run start times for execution.
- `0025` registers `evaluation-runner` as a writer for its `model.called`,
  `model.changed`, `budget.exhausted`, `output.invalid` and `citations.failed`
  audit events.

M5 local migrations `0026` and `0027` add the exchange outbox, released-reference
and dispatcher-lease tables, plus cloud report storage and the restricted cloud
event catalogue. `workflow-host` and `decision-service` can insert outbox entries
and released references; `boundary-gateway` reads those records, updates only
outbox delivery fields, reads released references, and owns the dispatcher lease.
It can insert and update cloud reports, while the database permits it to append
only the registered cloud report event types.

Cloud migrations `0001` to `0005` create the append-only cloud ledger, writer
catalogue and evidence procedures (`0001`); relay inbox, outbox and leases with
per-column permissions (`0002`); partner messages, requests, transitions and
notification requests with partner-partition access (`0003`); notification
delivery update rights (`0004`); and the `budget.exhausted` writer registration
for cloud `workflow-host` (`0005`). The cloud relay can receive from `l2c` and
send to `c2l`, but partner and notification services receive no queue rights.
Cloud intake can read and update partner messages and append only its assigned
cloud-ledger event types.

Commands lock the case row first and the decision row second with `UPDLOCK,
HOLDLOCK`, retaining both locks until the state change, audit records and events
commit together. The event sequencer uses an exclusive application lock to assign
positions to committed, unpositioned rows; the stream state retains the purge
watermark. Event positions below the watermark cannot be resumed.

Event inserts must be unpositioned, use the source and event types allowed for the
authenticated writing unit, and match an audit record in the same transaction.
Only the sequencer assigns positions.

Run outcome inserts lock the run before writing the outcome. If both the run and
its outcome record an input snapshot hash, the database refuses different hashes
whether the outcome or the proposal is recorded first.

Proposal submission locks its run after the case and decision and before reading
input labels. Input label inserts take the same run lock and are refused after a
proposal has been submitted, so the recorded label includes every accepted input.

---

Reviewed and curated with the help of AI.
