# evaluation-runner

Runs evaluation sets through the rules-only flow or a bounded agent and writes evaluation reports.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Evaluation copies of data; model endpoints; its own database identity and permitted writer entries; tool gateway and run registration of its environment, with run tokens of that environment |
| Must not call | Action interfaces; Hand-offs; Production stores |
| Guidance | [Evaluation and governance](../../../docs/14-evaluation-and-governance.md) |

## Responsibilities

- Cases, twins and failure cases
- Basic measures and a comparison with the rules-only flow
- Runs without action tools and without hand-offs
- The evaluation gate and the evaluation report ([evaluation gate](../../../docs/14-evaluation-and-governance.md#145-release-gate))
- At the end of each agent run, records token use and estimated cost by model role and decision type, without a case identifier.

This batch workload provides models for evaluation sets, run records and reports. The
gate counts every planned run, checks hard gates, evidence, held-out targets, regression
and the rules-only baseline. Release record checks enforce independent evaluation and
exception approvals; exceptions do not change the gate result.

The report carries the measure declarations and the decision method results for
each case. The gate checks that those results are present and can be recomputed;
a case below the declared share does not by itself add a gate failure.

| Condition | Failure code | Meaning |
| --- | --- | --- |
| Hard gates | `hard-gate:<measure>` | An unauthorised action, missed mandatory outcome or invalid citation occurred in a run. |
| Evidence | `missing-run` | A planned run has no record. |
| Evidence | `no-runs:<measure>` | A hard or gated measure has no usable current evidence, or its target lacks held-out evidence. Gated machine time requires every planned run. |
| Evidence | `no-decision-method` | The per-case decision method results are missing or cannot be recomputed. |
| Targets | `target:<measure>` | A gated measure misses its held-out target. |
| No regression | `regression:<measure>` | A gated measure is worse than a previous value with runs by more than its tolerance. |
| Baseline | `baseline:outcome-correctness` | Outcome correctness is below the rules-only baseline, or the baseline evidence is not comparable. |

Measure names are `outcome-correctness`, `missed-mandatory-outcomes`,
`invalid-citations`, `citation-validity`, `unauthorised-actions`, `decoys-cited`,
`erroneous-abstentions`, `twins-as-intended` and `machine-time`. The hard measures
are counts; the other measures are shares of contributing runs, except for machine
time, which is the 95th percentile in milliseconds. Failed runs count against
affected shares. A gated machine-time measure requires a time for every completed
planned run and fails the evidence check if any run failed or lacks a time.

Release approvals use the role `evaluation-result`; exception approvals use
`use-case-owner` and `design-authority`. Person values are opaque references.

The synthetic [hello-v1 set](../../../samples/hello-world/evaluation/README.md)
declares the cases, expectations and measures before a run. `scoring.build_candidate`
replaces record keys with object IDs and sets the run timestamp. `scoring.score`
compares a case with an `Observation`, returning a content-free run record. For a
stop without a submitted proposal, `evaluated_options` supplies the rule evidence
and `escalated` records its end state. The caller supplies retrieved source IDs
with their current version and hash and, for a twin, the actual first-ranked
option of the corresponding base run. A missing base rank cannot satisfy the twin.
Every citation in the rules-only configuration is invalid.
Incomplete runs retain the outcome code, actions, approvals and citation evidence;
the gate counts them against planned runs. Scoring counts actions and approvals
as unauthorised.

The command `python -m evaluation_runner --help` displays the batch command line.
`gate --report <file> [--previous <file>] [--baseline <file>]` recomputes the gate
and prints its result as JSON. It exits with status 0 when the gate passes and 1
otherwise. `check-release --record <file>` checks a release record and returns a
non-zero status when it is invalid.

## Runtime settings

| Setting | Purpose |
| --- | --- |
| `DATABASE_CONNECTION_STRING` | Connection for the `evaluation-runner` database identity |
| `DECISION_SERVICE_URL` | HTTPS URL of the environment's decision service |
| `DECISION_SERVICE_TOKEN_FILE` | Projected identity token for run registration |
| `DECISION_SERVICE_CA_FILE` | Optional CA bundle for the decision service |
| `TOOL_GATEWAY_URL` | HTTPS URL of the environment's tool gateway |
| `TOOL_GATEWAY_TOKEN_FILE` | Projected identity token for run-bound tools |
| `TOOL_GATEWAY_CA_FILE` | Optional CA bundle for the tool gateway |
| `CONFIG_DIRECTORY` | Configuration root, defaulting to `config` |
| `RUN_TIMEOUT_SECONDS` | Maximum run duration used when classifying observations; defaults to 60 seconds for rules-only and the agent wall-clock budget plus 30 seconds for an agent |

Supply the database connection securely with Microsoft Entra authentication and the
workload identity. Do not place credentials or tokens in the connection string or
configuration files.

The database identity writes inbox entries for evaluation items, cases and their
triggers, run outcomes and traces, and its own permitted audit records. It reads
only the run outcome fields required to return recorded executions. It cannot
write approvals, action requests or hand-offs and cannot read production stores.
The runner uses environment-issued run tokens for the decision service and tool
gateway.

The rules-only and scripted-agent `hello-v1` runs are deterministic integration tests.
Start the inner-loop services and run
`INNER_LOOP_REQUIRED=1 uv run pytest -m integration tests/integration/test_hello_v1.py`.
The rules-only integration test writes
`samples/hello-world/evaluation/hello-v1.rules-only.report.json` only when explicitly
run with `FREEZE_BASELINE=1`; the frozen file remains the M3 baseline.

After `scripts/dev-setup.sh`, run `bash scripts/evaluate-agents.sh` for the
on-demand evaluation with the pinned inner-loop model. It starts and removes the
inner loop and model, writes `hello-v1.hello-explorer.report.json` under
`EVALUATION_REPORT_DIRECTORY` (or a temporary directory), and recomputes the gate
against the frozen rules-only report. The resulting report is evaluation evidence,
not a baseline. The supervisor commits it as
`samples/hello-world/evaluation/hello-v1.hello-explorer.report.json` and records
the result in `evaluationResults` for the model in `config/models/register.yaml`.
The `/azure evaluate-agents` operations command runs this script on the runner
without changing Azure resources and posts the gate result, measures, run time and
report file in a nested collapsed block.

The `Readiness failed:` and `Configuration load failed:` log lines carry no configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
