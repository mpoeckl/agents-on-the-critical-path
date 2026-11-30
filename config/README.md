# Configuration

Configuration as code: every artefact here is versioned, reviewed and released through the pipeline, and every audit record names the versions that applied. Planned for the implementation phase.

| Folder | Content | Approved by |
| --- | --- | --- |
| `models/` | Model roles per zone and environment: endpoint, deployment or model name, authentication mode, limits | Design authority |
| `agents/` | Agent specifications and prompt templates | Design authority |
| `tools/` | Tool manifests per decision right | Design authority |
| `rule-sets/` | Rule set metadata and parameters | Owning business function |
| `decision-types/` | Decision type configuration: approvers, validity, hand-off, read-back, switches | Use-case owner |
| `release-contracts/` | Release contracts of outbound message types | Data owner |
| `telemetry/` | Attribute allowlist for telemetry | Security |

Configuration never contains secrets, real data or expected results of evaluations.

---

Reviewed and curated with the help of AI.

