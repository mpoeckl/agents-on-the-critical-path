# Configuration

Configuration as code: every artefact here is versioned, reviewed and released through the pipeline, and every audit record names the versions that applied. A release of a decision type, rule set or workflow definition (with its ranking objective) declares what it "applies to": `new-proposals` (the default) or also `open-decisions`. The hello-world releases are `hello-limits` 1.2.0 and `hello-request` 1.

| Folder | Content | Approved by |
| --- | --- | --- |
| `models/` | Model roles per zone and environment: endpoint, deployment or model name, authentication mode, limits, client profile | Design authority |
| `agents/` | Agent specifications and prompt templates | Design authority |
| `tools/` | Tool manifests per decision right | Design authority |
| `rule-sets/` | Rule set metadata and parameters | Owning business function |
| `decision-types/` | Decision type configuration: approvers, validity, hand-off, read-back with its deadline, limits with their scopes, switches | Use-case owner |
| `workflows/` | Workflow definitions: trigger, validation, context tools, candidate provider, optional agent, rule sets with their ranking objective, decision type | Use-case owner, design authority |
| `release-contracts/` | Release contracts of outbound message types | Data owner |
| `telemetry/` | Allowlist of telemetry fields and value formats | Security |

Configuration never contains secrets, real data or expected results of evaluations.

The hello-world rule set uses `effortHours` values from `list_hello_options` and
`estimate_effort`, and checks the `asOf` field of records from `sample-record`.
Every sample reference record stores `plannedEffort` (integer hours, changed by
the hand-off), `asOf` (UTC confirmation time), `reporters` (permitted senders)
and `options` (catalogue entries with `optionId` and integer `effortHours`) in
its `fields` object. See the [sample reference record](../samples/hello-world/README.md#sample-reference-record).

---

Reviewed and curated with the help of AI.
