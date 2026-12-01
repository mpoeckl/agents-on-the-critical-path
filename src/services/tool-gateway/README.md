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
rule set, run-scoped invocation of the sample read tools, and candidate reference validation.

## Internal tools API

`POST /internal/v1/tools/{tool}` permits `workflow-host` and `evaluation-runner` with
`tools.invoke` and a `Run-Token` header. The body is `{"arguments": {"objectIds": [...]}}`,
with one to ten unique, non-empty object identifiers. The gateway verifies the run and its
workflow, applies the scope from the token, and permits only the workflow's context tools
and candidate provider.

`get_reference_record` returns matching source records. `list_hello_options` returns the
options in those records in deterministic source and option order. Each result includes
source, source ID, source version, retrieval time, data class, restrictions and fields.
When the candidate provider reads source records with no candidates, it returns an empty
records list. If no source records are found, the call answers `not-found`.
The response contains the tool name, records and stored evidence hash as `resultHash`.
Calls and refusals are recorded in the decision log; result evidence and each result label
are stored with the call in one transaction. Labels include all results, whether cited or
not, and sources consumed by the candidate provider even when they have no options.

The time limit of a tool covers its connector response. A slow sender can hold the
connector call until the client's HTTP timeouts end. A connector response larger than the
tool's maximum result size is refused, even if the tool's own result would be smaller.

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
Both routes accept an empty `options` list and return empty `evaluations`; rankings also
return an empty `ranking` while retaining `ruleSets` and `rankingObjective`.

Every evaluation or ranking with a run token appends `rules.evaluated` before answering,
in the same transaction as one `rule-evaluation` evidence item. The event carries the run
chain, tool-gateway actor, run fields, `decisionType`, `workflow` and `ruleSets`; evidence
uses `OptionEvaluation.to_contract()` for facts and results per rule and option. A
decision-service re-check without a run token records no gateway event. The evidence
label combines all labels recorded for the run, including its triggering input and tool
results, with the run's organisational-unit restriction. The request body cannot set or
lower this label. A run with no recorded input label is refused as `refused:unlabelled-run`
without a gateway record.

## Candidate validation API

`POST /internal/v1/validations` permits only `workflow-host` with `validation.check`.
It does not accept or require a run token. Its body is
`{"workflow":"hello-request@1","objectIds":["..."],"sender":"..."}` with one to ten
object identifiers. The named workflow must exist and its `validation` tool must have a
validation implementation.

When all references exist, the sender may report on each, and all objects belong to one
organisational unit, the response is
`{"valid":true,"objects":[{"objectId":"...","version":"...","organisationalUnit":"..."}]}`.
Otherwise it returns `{"valid":false,"outcome":"not-found"}`,
`{"valid":false,"outcome":"sender-refused"}` or
`{"valid":false,"outcome":"units-differ"}`. Validation calls have no access scope and
return no record fields or other content; the workflow host records the candidate outcome.

## Configuration and running

Set `CONFIG_DIRECTORY` (default `config`) to the directory containing `decision-types`,
`rule-sets` and `workflows`, and `CONTRACTS_DIRECTORY` (default `contracts`) to the contracts.
Set `RUN_TOKEN_PUBLIC_KEY_FILE` to the Ed25519 PEM public key, and
`RUN_TOKEN_ENVIRONMENT` and `RUN_TOKEN_KEY_ID` to its environment and key identifier
(both default to `local`). Configure Kubernetes TokenReview with `SERVICE_TOKEN_AUDIENCE`
and the JSON service-account-to-unit mapping in `SERVICE_ACCOUNT_UNITS`. Set
`CONNECTOR_HOST_URL` and `CONNECTOR_HOST_TOKEN_FILE` for the HTTPS connector client;
`CONNECTOR_HOST_CA_FILE` optionally specifies its CA bundle. Supply
`DATABASE_CONNECTION_STRING` securely with an identity-based database connection. Missing
keys, connector or database configuration, an unavailable database, or invalid configuration
make `/readyz` fail. `/healthz` remains available for liveness.
Configuration and keys must be mounted into the service image.

Run locally with `uv run python -m tool_gateway`. The port defaults to 8000 and can be set
with `PORT`.

---

Reviewed and curated with the help of AI.
