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

---

Reviewed and curated with the help of AI.
