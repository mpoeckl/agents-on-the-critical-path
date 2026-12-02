# Workflow template

Copy `workflow.yaml`, `candidate_provider.py` and `test_workflow.py`. Rename the
definition to `<workflow>-<version>.yaml` in `config/workflows/`, as required by
`load_workflow_definitions`, and replace the example identifiers with released
configuration and registered tools. Add the optional `agent` field with a
released `<agent>@<version>` specification to enable an agent step. Without it,
the workflow is the rules-only flow.

## Definition fields

Use the spelling in the decision type configuration:

- `workflow` and `version` identify the immutable workflow release.
- `appliesTo` is `new-proposals` or `open-decisions`.
- `decisionType` names a released decision type.
- `trigger` names the candidate event type and schema version.
- `validation` names the registered tool that checks references and sender.
- `contextTools` lists registered tools that read the context.
- `candidateProvider` names a deterministic tool that lists every candidate.
- `ruleSets` lists released rule sets applied to every candidate.
- `rankingObjective` gives the ordered criteria, ending in `option_id`.
- `action` optionally binds a non-binding action type to option values and a
  validity period. The runtime requests it only when its limits pass and the
  decision type permits the action.

There is one active definition per trigger and decision type. Reject definitions
that name an unreleased decision type or rule set, or an unregistered tool. The
candidate provider returns each candidate with its source, source version and
retrieval time, in a stable order for the same inputs. Its records feed both the
rules-only flow and the agent fallback; every candidate receives the same rules
and ranking as an agent nomination.

Record the workflow and version in every run. Do not resume checkpoints written
by another workflow version; stop with `workflow-version-changed` and request a
new run. Build the rules-only flow first. For a workflow with an agent, bind the
fallback test to a case with `agentStep` off and verify that no model call is
made, `run.fallback` records `agent-step-off`, and the submitted candidates are
those of the candidate provider.

## Required tests

Bind the reusable tests to a real released definition. Check the rules-only path
end to end, including a submitted proposal version with rule results for every
candidate and ranking by the objective. Call the candidate provider twice with
the same inputs and check candidate identity and order. Resume checkpoints from
another workflow version and check `workflow-version-changed`. Refuse a rule set
or tool that has no release.

Approval: use-case owner and design authority.

---

Reviewed and curated with the help of AI.
