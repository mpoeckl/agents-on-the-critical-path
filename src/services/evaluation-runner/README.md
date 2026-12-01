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

The command `python -m evaluation_runner --help` displays the batch command line.
The runs of `hello-v1` and report generation follow in M3-10b; scoring and the
evaluation set follow in M3-10a.

---

Reviewed and curated with the help of AI.
