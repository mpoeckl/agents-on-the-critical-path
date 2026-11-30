# Documentation overview

The guidance describes a reference architecture for bounded AI agents that support time-critical coordination in regulated operations. It separates what must stay under the operator's control from what can run in a public cloud region, and it keeps every binding change with an accountable person.

## Documents

| No. | Document | Purpose |
| --- | --- | --- |
| 01 | [Introduction](01-introduction.md) | The problem, when the pattern applies, scope and assumptions |
| 02 | [Principles and decisions](02-principles-and-decisions.md) | Architecture principles and key decisions, with [architecture decision records](adr/README.md) |
| 03 | [Logical architecture](03-logical-architecture.md) | Hosting zones, data classes, building blocks, deployment units, information model, end-to-end flow |
| 04 | [Agent and rules framework](04-agent-and-rules-framework.md) | How deterministic rules and bounded agents work together |
| 05 | [Decision and action protocol](05-decision-and-action-protocol.md) | From proposal to reconciled commit; non-binding actions; recovery rules |
| 06 | [Decision log and observability](06-decision-log-and-observability.md) | The logging framework for decisions, actions, evidence and telemetry |
| 07 | [Zone exchange](07-zone-exchange.md) | Communication between the local zone and the cloud zone |
| 08 | [Azure architecture](08-azure-architecture.md) | Azure services per zone, network, Azure Local deployment, planes between the zones |
| 09 | [Security architecture](09-security.md) | Security zones, identities, permissions, data protection, AI-specific threats |
| 10 | [API reference](10-api-reference.md) | Interfaces for client applications and partners |
| 11 | [Extending the framework](11-extending-the-framework.md) | Extension points and the templates that come with them |
| 12 | [Test environment](12-test-environment.md) | Testing the local zone without Azure Local hardware |
| 13 | [Deployment and operations](13-deployment-and-operations.md) | Environments, delivery, resilience and day-two operations |
| 14 | [Evaluation and governance](14-evaluation-and-governance.md) | Evaluation against the rules-only baseline, change control, regulatory considerations |
| 15 | [Implementation plan](15-implementation-plan.md) | Scope of the deployable reference implementation |
| | [Glossary](glossary.md) | Terms used throughout |
| | [References](references.md) | Microsoft documentation and other sources |

## Reading routes

| Role | Recommended route |
| --- | --- |
| Enterprise architect | 01, 02, 03, 08 (overview and planes), 14 |
| Solution architect | 01 to 07, 10, 11 |
| Platform and cloud architect | 03, 07, 08, 12, 13 |
| Security architect | 02, 07, 09, 06, 08 (planes between the zones) |
| Developer of agents and connectors | 04, 05, 06, 10, 11, 15 |
| Risk, compliance and governance | 01, 05, 06, 14 |

## Conventions

- **Local zone** and **cloud zone** name the two hosting zones throughout. The local zone is the protected zone in the operator's data centres; the cloud zone is the exchange zone in an Azure region.
- **Must** marks a rule of the reference architecture. **Should** marks a recommendation that an implementation may replace with an equivalent control.
- **Preview** marks a Microsoft feature that was not generally available when the guidance was written. Each preview dependency has a generally available fallback.
- Diagrams are SVG files in [images](images). Sequence and state diagrams use Mermaid, which GitHub renders in place.

---

Reviewed and curated with the help of AI.
