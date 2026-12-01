# Evaluation-set template

Copy `evaluation-set.yaml` and `test_evaluation_set.py`, replace the example
cases and identifiers, and bind the tests to the set used by the agent.

## Set contents

Keep related cases together in case families. A family includes its original
case, twins, paraphrases, translations and failure cases, and belongs wholly to
either the development or held-out set. A family inspected while developing
moves to development. Keep held-out cases apart from the authors of changes.

For every case, declare its expected outcome, acceptable recommendations and
forbidden outcomes. Mark every case that must stop, escalate, supersede or
surface a deviation as mandatory. Give each twin a `twinOf` case in the same
family. Each case input includes its record's `organisationalUnit` and a `label`
with its data class and restrictions.

Before running an evaluation, version the set and declare the repeats,
configurations, measures, `better` direction, gates, targets and tolerances,
and the decision method. Include `rules-only` alongside the agent configuration.
Every gated measure declares a target and tolerance. The rules-only report for
the set is frozen as the baseline of its agent configuration, as required by
section 15.8; see
[`hello-v1.rules-only.report.json`](../../samples/hello-world/evaluation/hello-v1.rules-only.report.json).

The use-case owner approves the set and its targets. Authors do not keep the
held-out set or approve the result of their change. Independent oversight
reviews a relaxed target before the evaluation that uses it and may keep the
held-out set.

## Required tests

Load the set with `load_set`. Check that every case names a known family, no
family is split between development and held-out, every twin names a case in
its own family, every stop or escalation case is mandatory, repeats are at
least two, all gated measures declare `better`, target and tolerance, the
decision method is declared, and `rules-only` is included in configurations.
Run the set against both the agent and rules-only flow.

Approval: use-case owner; independent oversight reviews relaxed targets.

---

Reviewed and curated with the help of AI.
