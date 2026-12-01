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

Ledger tables, append-only and updatable, are extended only with nullable columns;
their columns are never dropped or changed.

Create databases with `ALLOW_SNAPSHOT_ISOLATION ON`; SQL Server requires snapshot
isolation when verifying database ledger digests.

The local `ops` schema holds the operational store. The `decision-service` role can
read, insert and update its tables and may delete only decision events for retention.
The `workflow-host` role may read and insert cases and requesters, update only a
case's `updated_at`, insert run outcomes, trace steps and decision events, and read
switches. The `tool-gateway` role may read runs and insert run input labels. Other
roles have no operational-store permissions.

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
