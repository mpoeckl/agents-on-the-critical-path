# evaluation-runner

Runs evaluation sets through the agent and the rules-only flow.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Evaluation copies of data; Model endpoints; Tool gateway and run registration of its environment, with run tokens of that environment |
| Must not call | Action interfaces; Hand-offs; Production stores |
| Guidance | [Evaluation and governance](../../../docs/14-evaluation-and-governance.md) |

## Responsibilities

- Cases, twins and failure cases
- Basic measures and a comparison with the rules-only flow
- Runs without action tools and without hand-offs
- The evaluation gate and the evaluation report ([evaluation gate](../../../docs/14-evaluation-and-governance.md#145-release-gate))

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
The runs of `hello-v1` and report generation follow in M3-10b.

---

Reviewed and curated with the help of AI.
