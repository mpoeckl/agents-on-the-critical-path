# Decision type template

Copy `decision-type.yaml` and replace every example value. The release must validate
with `load_decision_types` and the decision type schema.

## Fields to decide

Declare every field from section 5.8:

- `id`, `version` and `appliesTo`: choose a stable identifier, release number and whether
  the release applies to new proposals or open decisions.
- `maximumDecisionRight`: set the highest permitted decision right, from R0 to R3.
- `approverMapping`: name the accountable role, its required unit and clearance
  attributes, clearance and restrictions. Map each rule reason that needs a distinct
  consent to its consent role.
- `committerRole`: name the role that commits the approved change in the system of record.
- `segregationOfDuties`: keep both exclusions enabled. Neither the case opener nor the
  triggering-input supplier may approve, consent or reject.
- `deadlineSeconds`, `approvalValiditySeconds` and `handoffValiditySeconds`: set
  positive durations. Approval validity must not exceed the decision deadline.
- `handoffTemplate`: map each changed field to a named value of the approved option and
  state its unit. Values must originate in tool results, not model text. The generated
  hand-off also identifies each affected object and its base version.
- `readBack`: choose a reference-field match or an object, user and time-window match.
  Set a positive polling interval and a deadline after hand-off validity, allowing the
  system of record time to expose a commit.
- `r3`: decide whether non-binding actions are allowed. If allowed, name their limits
  rule set and set number, quantity and duration limits with their scope.
- `escalationOwner`: name the owner for escalated cases and unknown outcomes.
- `rulesOnlyFallback`: decide whether the rules-only path replaces an unavailable or
  stopped agent step.
- `switches`: set the initial agent, R3, intake and suspension states.
- `retention`: name the evidence retention rule and its positive period in days.

## Hand-off and read-back

Build a hand-off from the approved option's values named by `handoffTemplate`, the
proposal's base versions, a unique hand-off reference and a fixed `validUntil`. A read
back matches by that reference, or by the configured object and time window and
optionally the committing user. Never match by committed values. Classify every
candidate with the protocol and keep reading until each object is found or the
read-back deadline passes.

## Required tests

Use `test_decision_type.py` as a reusable test class and provide a `decision_type`
fixture loaded from the adopter's configuration. Check schema loading, approver and
consent requirements for every feasible option, no requirements for infeasible
options, refusal of the case opener and triggering-input supplier, positive and
ordered expiry durations, and committed-as-approved, committed-with-deviation,
conflict and outcome-unknown read-back outcomes. The suite needs no database.

Approval: use-case owner.

---

Reviewed and curated with the help of AI.
