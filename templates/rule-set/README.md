# Rule set template

Copy `rule-set.yaml`, `rule_set.py` and `test_rule_set.py` and replace the example
identifiers, facts, parameters and golden cases. The release must load with
`load_rule_sets`; name the released file `<id>-<version>.yaml` as required by the loader.
The implementation must follow the fixed `RuleSet` interface.

## Capability contract

Write all five elements in `contract`:

- **Inputs:** name each required fact and list every accepted source. A fact from another
  source is missing.
- **Method and owner:** describe the deterministic method and name the owning business
  function.
- **Output:** state the result and its unit.
- **Not assessable:** state the response to missing, stale and contradictory inputs.
  Mandatory unknowns remain `not_assessed` and make an option infeasible.
- **Tests:** name the golden cases and keep their expected result and reason for every
  rule and option.

## Implementation and release

Compose the fixed interface from generic building blocks such as `threshold` and
`input_freshness`. Keep limits and freshness ages in the release's `parameters`, not in
the implementation. State whether the release is safety relevant in `safetyRelevant`.
Safety-relevant rule sets need their own deployment unit and the operator's qualification
process. `appliesTo` states whether the release affects new proposals or open decisions.

## Required tests

Provide `rule_set` and `golden_cases` fixtures for the reusable test class. Include
representative and boundary cases, and for each contract input include missing and
contradictory cases that return `not_assessed`; include stale cases where a source has a
maximum age. No such input may pass, and a mandatory `not_assessed` makes the option
infeasible. Repeating an evaluation with the same inputs must give the same results.

Approval: owning business function.

---

Reviewed and curated with the help of AI.
