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
| `telemetry/` | Allowlist of telemetry fields and value formats | Security |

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

---

Reviewed and curated with the help of AI.
