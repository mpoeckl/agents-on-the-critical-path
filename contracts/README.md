# Contracts

Machine-readable contracts of the reference implementation. They are planned for the implementation phase; the guidance describes their content.

| Folder | Content | Guidance |
| --- | --- | --- |
| `api/` | OpenAPI 3.1 descriptions of the Decision API and the partner API | [API reference](../docs/10-api-reference.md) |
| `exchange/` | CloudEvents envelope profile and message type schemas (release contracts are configuration, in `config/release-contracts/`) | [Zone exchange](../docs/07-zone-exchange.md) |
| `decision/` | Proposal version, decision, approval, hand-off, reconciliation, non-binding action | [Decision and action protocol](../docs/05-decision-and-action-protocol.md) |
| `decision-log/` | Audit record and evidence reference | [Decision log and observability](../docs/06-decision-log-and-observability.md) |
| `agents/` | Output schemas of the hello-world agents | [Agent and rules framework](../docs/04-agent-and-rules-framework.md) |

All schemas use JSON Schema Draft 2020-12, refuse unknown properties and carry a version in their identifier. Agent output schemas also stay within the JSON Schema subset of the client profile of their model role.

---

Reviewed and curated with the help of AI.
