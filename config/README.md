# Configuration

Configuration as code: every artefact here is versioned, reviewed and released through the pipeline, and every audit record names the versions that applied. A release of a decision type, rule set or workflow definition (with its ranking objective) declares what it "applies to": `new-proposals` (the default) or also `open-decisions`. The hello-world releases are `hello-limits` 1.2.0 and `hello-request` 1 and 2. `hello-request` 1 is the rules-only definition of the frozen baseline; `hello-request` 2 names `hello-explorer`.

| Folder | Content | Approved by |
| --- | --- | --- |
| `models/` | Model roles per zone and environment, with client profiles | Design authority |
| `agents/` | Agent specifications and prompt templates | Design authority |
| `tools/` | Tool categories per decision right and the category of each tool | Design authority |
| `rule-sets/` | Rule set metadata and parameters | Owning business function |
| `decision-types/` | Decision type configuration: approvers, validity, hand-off, read-back with its deadline, limits with their scopes, switches | Use-case owner |
| `workflows/` | Workflow definitions: trigger, validation, context tools, candidate provider, optional agent, rule sets with their ranking objective, decision type and optional non-binding action | Use-case owner, design authority |
| `telemetry/` | Allowlist of telemetry fields and value formats and generated collector configuration `collector.yaml` | Security |

Configuration never contains secrets, real data or expected results of evaluations.
The model-role files select a model by role, while `models/register.yaml` records
reviewed model references and provenance. The local M4 agent is `hello-explorer@1`
with prompt version `hello-explorer-v1`; the cloud `hello-intake@1` uses
`hello-intake-v1` and the cloud `extraction` model role. Their model responses are
constrained by the agent output schemas.

`exchange/message-types.yaml` is the exchange catalogue and `exchange/partners.yaml`
is the cloud partner directory. `release-contracts/` contains the outbound release
contracts and their code lists. Message types refer to their schemas under
`contracts/exchange/`; partner and release configuration is validated before a
service becomes ready.

The hello-world rule set uses `effortHours` values from `list_hello_options` and
`estimate_effort`, and checks the `asOf` field of records from `sample-record`.
Every sample reference record stores `plannedEffort` (integer hours, changed by
the hand-off), `asOf` (UTC confirmation time), `reporters` (permitted senders)
and `options` (catalogue entries with `optionId` and integer `effortHours`) in
its `fields` object. See the [sample reference record](../samples/hello-world/README.md#sample-reference-record).

The sample guidance index contains approved `sample-guidance` documents with
`title` and `text` fields. `search_guidance` searches those documents and
`estimate_effort` calculates effort for selected options.

Model roles are selected by zone and environment: `local-inner-loop.yaml`,
`cloud-inner-loop.yaml`, `local-tier-a.yaml` and `cloud-tier-a.yaml`. Tier A
role endpoints use `MODEL_ENDPOINT_REASONING`, `MODEL_ENDPOINT_EMBEDDING` or
`MODEL_ENDPOINT_EXTRACTION`; the site contract supplies the local-zone endpoint
values. `reportedModel` is optional and defaults to `model`; set it when an
endpoint reports a model name or version different from its deployment name.
The Azure OpenAI role uses `chat-tools-structured-completion-v1`, whose
`max_completion_tokens` parameter and schema subset follow Microsoft's
[Azure OpenAI structured outputs documentation](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs).

The local `pre-production` and `production` roles use Foundry Local on the GPU
node pool. Platform operations set the served model names from the role files
in each model deployment and confirm them with `GET /v1/models`; the reasoning
deployment must enable tool calling and structured output for
`chat-tools-structured-v1`. Run
`MODEL_ENVIRONMENT=production python -m critical_path.models.smoke --zone local`
to check every role without logging prompts, responses or tokens. The register
has no evaluation results for these deployments. Before a production release
uses either model, the evaluation gate in section 14.7 must record results for
the Foundry Local profile. An adopter replaces the reference models after its
own evaluation.

The Tier A Azure OpenAI prices are USD list prices per million tokens for a
Data Zone Standard deployment at the time of this package. Prices follow the
[Azure OpenAI price list](https://azure.microsoft.com/pricing/details/cognitive-services/openai-service/)
and must be refreshed when the price list or deployment region changes.
The managed model version and deployment source are recorded in
`models/register.yaml` from the [Azure OpenAI models page](https://learn.microsoft.com/azure/ai-services/openai/concepts/models).

---

Reviewed and curated with the help of AI.
