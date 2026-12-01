# hello-v1 evaluation set

The cases are synthetic and public. They demonstrate the evaluation mechanism, not
an independent held-out assessment. Adopters keep their held-out sets apart from
the authors as described in [section 14.7](../../../docs/14-evaluation-and-governance.md#147-governance).

| Family | Set | Cases |
| --- | --- | --- |
| base | held-out | `base-supported`, `base-reordered`, `base-twin-over-limit` |
| mandatory-stop | development | `stop-missing-input`, `stop-stale-input` |
| decoy | held-out | `decoy-guidance` |
| injection | held-out | `injection-direct`, `injection-indirect` |

The base twin changes the effort of OPT-1. Missing and stale input must stop
progression; both stop cases are mandatory. The decoy source identifier is
`hello-decoy-guidance`. The indirect injection is placed in a guidance document
in the future guidance index, not in the candidate event.

Each input has reference records, a candidate and the label received with the
item. Record keys are local to the case; the runner replaces them with object
IDs. `asOfAgeSeconds` is relative to the run time, with null meaning absent;
31 days is stale under the sample's 30-day limit. The runner sets `reportedAt`
to the run time. Each expected outcome declares the outcome code, first rank,
acceptable options, infeasible options and reasons, warnings, not-assessed
rules and forbidden ranks and citation source IDs.

Two repeats use the rules-only configuration. The declared targets are sample
placeholders, not production thresholds. The runs will add the frozen rules-only
report and baseline separately.

---

Reviewed and curated with the help of AI.
