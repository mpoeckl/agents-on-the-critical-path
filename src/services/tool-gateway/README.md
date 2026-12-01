# tool-gateway

Policy enforcement point for agent tools and home of the deterministic services.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Local zone: Connector host read APIs, including reference and sender validation; retrieval index; embedding model endpoint for retrieval; calculation adapters on scenario copies; rule sets; run registration of decision-service, for withdrawn sources; run records and their cases (read) and the labels of its tool results (append) in the operational store; the decision log (append, its event types). Cloud zone: Rule sets for the intake workflow; released reference data within the partner partition of the stored message |
| Must not call | Local zone: Action and commit interfaces; exchange queues; language model endpoints. Cloud zone: Local resources; partner interfaces; queues |
| Guidance | [Tools and the tool gateway](../../../docs/04-agent-and-rules-framework.md#46-tools-and-the-tool-gateway) |

## Responsibilities

- Manifest, argument, scope, budget and data class checks for every tool call, with a record of its sources and their data class and access attributes
- Rule sets, ranking and calculation adapters
- Retrieval with the access filter before the search

The current service implements rule evaluation and ranking with the released `hello-limits`
rule set. Tool invocation, validation calls and audit records are not yet implemented.

## Internal rules API

Both routes require a service account bearer token. `workflow-host` and `evaluation-runner`
also supply a `Run-Token` header. The gateway verifies it and selects the rule set releases
and ranking objective from the workflow definition named by the token. Callers cannot supply
these settings.

- `POST /internal/v1/rules/evaluations`: `workflow-host`, `evaluation-runner` or
  `decision-service`. The latter calls without a run token and must supply `ruleSets` as
  exact release references recorded by the proposal version, such as `hello-limits@1.2.0`.
  Run callers must not supply `ruleSets`.
- `POST /internal/v1/rules/rankings`: `workflow-host` or `evaluation-runner` with a run
  token. It evaluates the options itself and ranks the feasible ones.

The request body for both routes has `options` and `records`. Each option has an `optionId`
and `values`; each value has `name`, `value`, `origin`, `source`, `sourceVersion` and optional
`unit` and `retrievedAt`. Each record has `source`, `sourceId`, `sourceVersion`, `retrievedAt`
and `fields`, with optional `dataClass` and `restrictions`. Times must have a time zone.
The evaluation response contains `ruleSets` and `evaluations` in option order, including
feasibility, rule results and required acknowledgements. Ranking adds `ranking` and
`rankingObjective`; infeasible options have a null rank and a reason.

## Configuration and running

Set `CONFIG_DIRECTORY` (default `config`) to the directory containing `decision-types`,
`rule-sets` and `workflows`, and `CONTRACTS_DIRECTORY` (default `contracts`) to the contracts.
Set `RUN_TOKEN_PUBLIC_KEY_FILE` to the Ed25519 PEM public key, and
`RUN_TOKEN_ENVIRONMENT` and `RUN_TOKEN_KEY_ID` to its environment and key identifier
(both default to `local`). Configure Kubernetes TokenReview with `SERVICE_TOKEN_AUDIENCE`
and the JSON service-account-to-unit mapping in `SERVICE_ACCOUNT_UNITS`. Missing keys or
invalid configuration make `/readyz` fail. `/healthz` remains available for liveness.
Configuration and keys must be mounted into the service image.

Run locally with `uv run python -m tool_gateway`. The port defaults to 8000 and can be set
with `PORT`.

---

Reviewed and curated with the help of AI.
