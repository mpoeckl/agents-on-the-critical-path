# Contracts

Machine-readable contracts of the reference implementation. Schema identifiers use
`urn:schema:<name>:<major>`. They are identifiers for local contract references and are never
resolved over the network.

| Folder | Content | Guidance |
| --- | --- | --- |
| `api/` | OpenAPI 3.1 description of the Decision API | [API reference](../docs/10-api-reference.md) |
| `exchange/` | CloudEvents envelope profile; `candidate-event`, `partner-report`, `partner-request` and `notification-request` schemas | [Zone exchange](../docs/07-zone-exchange.md) |
| `decision/` | Proposal version, decision, approval, hand-off, reconciliation, non-binding action | [Decision and action protocol](../docs/05-decision-and-action-protocol.md) |
| `decision-log/` | Audit record and evidence reference | [Decision log and observability](../docs/06-decision-log-and-observability.md) |
| `agents/` | Structured output schemas for hello-world agents | [Agent and rules framework](../docs/04-agent-and-rules-framework.md) |
| `api/partner-api.openapi.yaml` | Partner message submission, status, requests and responses | [Partner API](../docs/10-api-reference.md#106-partner-api-cloud-zone) |

`common.schema.json` contains definitions shared by the contracts. Every schema uses JSON Schema
Draft 2020-12, refuses unknown properties and carries its major version in its identifier. The
`data` member of the envelope is validated against the schema of its message type (section 7.4 of
the zone exchange guidance). Examples live under each contract folder's `examples/` directory.
An example is validated against the schema named by the part of its filename before the first
dot; for example, `audit-record.json` and `audit-record.<variant>.json` use
`audit-record.schema.json`.

The shared definitions, exchange envelope, inbound and outbound exchange message
schemas, decision-log contracts, decision object schemas, Decision API and partner
API descriptions, and the `hello-explorer` and `hello-intake` output schemas are implemented.
Agent output schemas also
stay within the JSON Schema subset of the client profile of their model role.

---

Reviewed and curated with the help of AI.
