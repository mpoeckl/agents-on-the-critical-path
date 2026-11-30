# Framework packages

The `critical-path-framework` distribution provides the `critical_path` import package.
The initial skeleton contains `core`, `decision_log`, `telemetry` and `security`.
Their responsibilities and the packages planned for later milestones are listed in
[section 15.4](../../docs/15-implementation-plan.md#154-framework-packages).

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

Use `critical_path.core.migrations.apply_migrations(connection, directory)` to apply
the forward-only SQL scripts in a dedicated database connection.

---

Reviewed and curated with the help of AI.
