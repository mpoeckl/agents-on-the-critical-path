# tool-gateway

Policy enforcement point for agent tools and home of the deterministic services.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Local zone: connector-host read APIs, including candidate reference and sender validation; retrieval index and its embedding model endpoint for retrieval; calculation adapters on scenario copies; rule sets; the run registration interface of `decision-service` for withdrawn sources; run records and cases (read) and tool-result labels (append) in the operational store; decision log (append, its event types). Cloud zone: rule sets for intake and released references within the partner partition of the stored message |
| Must not call | Local zone: Action and commit interfaces; exchange queues; chat model endpoints. Cloud zone: Local resources; partner interfaces; queues |
| Guidance | [Tools and the tool gateway](../../../docs/04-agent-and-rules-framework.md#46-tools-and-the-tool-gateway) |

## Responsibilities

- Manifest, argument, scope, budget and data class checks for every tool call, with a record of its sources and their data class and access attributes
- Rule sets, ranking and calculation adapters
- Retrieval with the access filter before the search

The current service implements rule evaluation and ranking with the released `hello-limits`
rule set, run-scoped invocation of the sample tools, and candidate reference validation.

## Internal tools API

`POST /internal/v1/tools/{tool}` permits `workflow-host` and `evaluation-runner` with
`tools.invoke` and a `Run-Token` header. The body contains `arguments` and may contain
`"origin": "agent"` for a call proposed by the model. The gateway verifies the run and its
workflow, applies the scope from the token, and permits workflow calls only to the workflow's
context tools and candidate provider. An agent-origin call must also be in the bound agent's
manifest. For agent runs, every call consumes the recorded run budget before manifest or
argument checks. Tool-call use survives token renewal, and the wall-clock limit starts when
the run opens. Exhaustion and results outside the model role's data classes are recorded as
refusals and returned as `409` outcomes.
In an agent run, if any requested object is absent from the records returned within the run's
scope, the whole call answers `source-refused`; the gateway records no result label or evidence.
This keeps the model from distinguishing an object outside its scope from one that does not exist.

`get_reference_record` returns matching source records. `list_hello_options` returns the
options in those records in deterministic source and option order. Each result includes
source, source ID, source version, retrieval time, data class, restrictions and fields.
When the candidate provider reads source records with no candidates, it returns an empty
records list. If no source records are found, the call answers `not-found`.
`estimate_effort` accepts one to ten object IDs and option IDs, reads source records within
the run scope, and returns matching option effort and source provenance in source and option
order. Unknown option IDs are omitted; if none match, the call answers `not-found`.
The response contains the tool name, records and stored evidence hash as `resultHash`.
Calls and refusals are recorded in the decision log; result evidence and each result label
are stored with the call in one transaction. Labels include all results, whether cited or
not, and sources consumed by the candidate provider even when they have no options.
The tool-gateway actor in its records is `workload`, consistent with the distinction
between deployment units and external `system` actors ([section 6.3](../../../docs/06-decision-log-and-observability.md#63-audit-records)).

The time limit of a tool covers its connector response. A slow sender can hold the
connector call until the client's HTTP timeouts end. A connector response larger than the
tool's maximum result size is refused, even if the tool's own result would be smaller.

## Sample guidance index

The local SQL Server stores guidance segments in `retrieval.segment`. A guidance document
is a `sample-guidance` record with `title` and `text` fields. The indexing function
`tool_gateway.retrieval.index_documents` reads named documents through `connector-host`
with the supplied unit and restrictions, splits their text at blank lines and into
segments of at most 1000 characters, embeds the title and each segment, and replaces
the document's segments in a transaction. The caller supplies the configured embedding
model role alongside the embedding client. A document no longer returned by the connector
is removed from the index, as is a document that no longer qualifies. A failed connector
or embedding call leaves the previous segments in place for the next indexing pass.
`remove_documents` removes named documents from the index.
Indexing and removal of the same document are serialised. Connector reads and embedding
finish before the short replacement transaction. Searches use snapshot isolation and do
not wait for the indexing lock.
The indexing pass reads the `connector-host:sample` change feed, using each guidance
change's organisational unit and restrictions. It skips other source systems. The position
is stored in `retrieval.feed_position` only after all documents are indexed and their
current versions reported to `decision-service`. A session lock serialises passes across
replicas without holding a transaction while indexing. Failed passes repeat the batch.
Documents marked `withdrawn: true` lose their segments and are reported with a null
version, superseding open proposals that cite them. A changed document is reported with
its indexed version, superseding open proposals citing a different version.

`search_guidance` accepts `text` of 1 to 200 characters and an optional `limit` of 1 to 5
(default 3). The run scope filters the index in SQL before exact cosine and keyword
searches. Reciprocal rank fusion combines their top 20 results. Results carry their
source ID, version, retrieval time and document label; an empty search returns `not-found`.
The gateway records every returned segment's label and the result evidence as for other
tools.

The embedding model uses the `embedding` role in `models/local-${MODEL_ENVIRONMENT}.yaml`
and must have 384 dimensions. For a service-account-token endpoint, set `MODEL_TOKEN_FILE`
to the projected audience-bound token file. An index is tied to its embedding model name;
re-index documents when that model changes. The gateway refuses a search before embedding
when the role does not permit the run's recorded input classes. The run's clearance
alone does not determine the class of its inputs.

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

Set `CONFIG_DIRECTORY` (default `config`) to the directory containing `agents`,
`decision-types`, `models`, `rule-sets`, `tools` and `workflows`, and
`CONTRACTS_DIRECTORY` (default `contracts`) to the contracts. Agent specifications and tool
categories are loaded from `agents/` and `tools/manifests.yaml`; model roles are loaded from
`models/local-${MODEL_ENVIRONMENT}.yaml`. `MODEL_ENVIRONMENT` defaults to `inner-loop`.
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

Set `DECISION_SERVICE_URL` and `DECISION_SERVICE_TOKEN_FILE` to enable the indexing
worker, with optional `DECISION_SERVICE_CA_FILE`. `INDEX_INTERVAL_SECONDS` sets its
positive interval in seconds (default 30). The worker also requires valid configuration,
the connector and the database.

Run locally with `uv run python -m tool_gateway`. The port defaults to 8000 and can be set
with `PORT`.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
