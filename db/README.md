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

---

Reviewed and curated with the help of AI.
