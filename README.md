# AI Agents on the critical path

A reference architecture for bounded AI agents in regulated operations, with a protected local zone on Azure Local and a cloud zone in an Azure region.

> [!NOTE]
> An independent, personal project. Not an official Microsoft reference architecture, and not endorsed or supported by Microsoft. See the [disclaimer](#disclaimer).

![Reference architecture at a glance](docs/images/architecture-overview.svg)

## Why this reference architecture

Operators of critical infrastructure and regulated production lose time on the critical path when a change has to be detected, understood, recalculated and decided across many systems and partners. AI agents can shorten the time between a change and a decision. In regulated environments, two conditions apply to such agents:

1. **A named person commits every binding change.** Law, a licence, a contract or company policy assigns accountability for many entries in systems of record to a person. An agent that writes such an entry blurs that assignment.
2. **Sensitive data stays under the operator's control.** Some data classes may be processed, stored and logged only in the operator's own data centres. The agent, its logs and the language models that read this data have to run there as well.

A third condition follows from the business case: **the agent has to beat a rules-only baseline.** Much of the work on a critical path needs no AI. An agent is justified only where it outperforms deterministic rules on the same cases.

The reference architecture is designed to meet these conditions. Its short form is: **agents propose, people commit, data stays.**

## What it provides

| Deliverable | Content | Status |
| --- | --- | --- |
| Guidance | Principles, logical and Azure architecture, the rules and agent framework, the decision and action protocol, the decision log, the zone exchange, security, APIs, extension guide, test environment, operations and governance | Available for review |
| Deployable reference implementation | A generic framework with templates and placeholders for agents, tools, rule sets, system-of-record connectors, non-binding action adapters and message types; hello-world agents that demonstrate the framework end to end; infrastructure as code for both zones, with site adapters of the local zone for Azure Local and for a cloud site used for tests and development; basic tests | Available ([implementation plan](docs/15-implementation-plan.md), [getting started](docs/16-getting-started.md)) |

The reference architecture contains no use-case logic, no simulators and no end-user application. Client applications use the [Decision API](docs/10-api-reference.md).

## Deploy it

The [getting started guide](docs/16-getting-started.md) describes one path from an empty Azure subscription to a running deployment: prerequisites, the owner bootstrap script, the deployment commands, the verification and the removal.

## Principles in brief

| Principle | Design rule |
| --- | --- |
| Agents propose, people commit | No component holds credentials that can commit a binding change. Approved changes are handed off to the accountable person, who commits them in the system's own interface; the solution reads the result back, and only a commit that matches the approval closes a decision without a person's further input. |
| Data stays where its class allows | Two hosting zones by data class. Sensitive data, local models, decision state and logs stay in the local zone. |
| The local zone initiates | The local zone opens every connection to the cloud zone. Only allowlisted message types with released values cross the boundary. |
| Rules are computed | Deterministic services calculate every number, rule result and ranking. Models read, search, nominate and draft. |
| Agents run inside workflows | Workflows fix the sequence of steps. Agents choose tools and arguments within a manifest that follows from their decision right, within fixed budgets. |
| Evidence by design | Every proposal carries its sources and versions. Every transition is logged append-only. Telemetry carries identifiers, never content. |
| Beat the rules-only baseline | The deterministic flow is built first and kept as comparator and fallback. If a model is unavailable, the rules-only flow takes over where the decision type enables it, and existing procedures remain available. |

The full set of principles and the architecture decisions are in [Principles and decisions](docs/02-principles-and-decisions.md).

## Documentation

| Document | Content |
| --- | --- |
| [Introduction](docs/01-introduction.md) | Problem, applicability, scope, assumptions |
| [Principles and decisions](docs/02-principles-and-decisions.md) | Architecture principles and the key decisions with links to the decision records |
| [Logical architecture](docs/03-logical-architecture.md) | Hosting zones, data classes, building blocks, deployment units, information model, end-to-end flow |
| [Agent and rules framework](docs/04-agent-and-rules-framework.md) | Decision rights, bounded agents, tool gateway, rule sets, the rules-only flow, model access, untrusted content |
| [Decision and action protocol](docs/05-decision-and-action-protocol.md) | Proposal versions, approvals, hand-off, reconciliation, non-binding actions, recovery rules |
| [Decision log and observability](docs/06-decision-log-and-observability.md) | Audit records, evidence content, run trace, telemetry without content, event catalogue, retention |
| [Zone exchange](docs/07-zone-exchange.md) | Queues, envelope, release contract, schema validation, delivery guarantees, failure handling |
| [Azure architecture](docs/08-azure-architecture.md) | Service mapping, cloud zone, local zone on Azure Local, planes between the zones, connected and disconnected operation |
| [Security architecture](docs/09-security.md) | Security zones, identities, permission matrix, data protection, AI-specific threats, supply chain |
| [API reference](docs/10-api-reference.md) | Decision API, events, partner API and internal interfaces |
| [Extending the framework](docs/11-extending-the-framework.md) | How to add workflows, agents, tools, rule sets, connectors, action adapters, message types, decision types and model roles |
| [Test environment](docs/12-test-environment.md) | Cloud-only test environment for the local zone, the tiered validation strategy and the preparation of a test subscription |
| [Deployment and operations](docs/13-deployment-and-operations.md) | Environments, infrastructure as code, GitOps, release gates, resilience, degraded modes |
| [Evaluation and governance](docs/14-evaluation-and-governance.md) | Evaluation against the rules-only baseline, change control, regulatory considerations |
| [Implementation plan](docs/15-implementation-plan.md) | Scope and structure of the deployable reference implementation |
| [Getting started](docs/16-getting-started.md) | One path from an empty subscription to a running deployment, its verification and its removal |
| [Glossary](docs/glossary.md) and [references](docs/references.md) | Terms and sources |

Reading routes per role are in the [documentation overview](docs/README.md).

## Repository structure

```text
agents-on-the-critical-path/
├── docs/                 Guidance, diagrams and architecture decision records
├── contracts/            Message, event, decision-log and API contracts
├── config/               Configuration as code: model roles, agents, rule sets, decision types, release contracts
├── src/
│   ├── framework/        Shared framework packages
│   └── services/         Deployment units of both zones
├── templates/            Copy-and-adapt templates for extensions
├── samples/hello-world/  Hello-world agents, workflow, rule set, connector, message types and evaluation set
├── infra/                Bicep for the cloud zone and the local-zone site adapters for Azure Local and a cloud site
├── deploy/               Kubernetes manifests and GitOps configuration for the local zone
├── tests/                Basic tests of the framework
├── scripts/              Deployment and verification scripts
├── reviews/              External reviews of the guidance and their disposition
├── tools/diagrams/       Scripts that generate the diagrams in docs/images
└── LICENSE               MIT License
```

Each folder listed above, except `reviews/`, holds a README that describes its content.

## Scope and limits

- The reference architecture is guidance and a starting point, not a product. Each organisation validates it against its own obligations, risk appetite and platform standards.
- The reference implementation does not test GPU capacity, the SQL Server availability group of the `fidelity` profile, Azure Local platform updates, the local zone ingress address, the Azure Policy extension, Kubernetes audit events and Kubernetes upgrades on Azure Local, Arc gateway, GPU model serving, disconnected operation, test-site agent output quality or the boundary gateway certificate credential; see [known limitations](docs/15-implementation-plan.md#known-limitations).
- Statements about laws and regulations are design inputs, not legal advice.
- Service names, features and release status reflect Microsoft documentation as of November 2026. Check the current status before use; preview features are marked and have a generally available fallback.

## Licence

Licensed under the [MIT License](LICENSE). The licence covers all content of this repository, including the guidance, the diagrams and the scripts that generate them.

## Disclaimer

This repository is an independent, personal project. It is not an official Microsoft reference architecture, product or publication, and it is not endorsed, maintained or supported by Microsoft. The content reflects the personal view of the author, not a position of Microsoft.

The guidance and any code are provided as is, without warranty of any kind and without support, as set out in the [MIT License](LICENSE).

Microsoft, Azure and related product names are trademarks of the Microsoft group of companies. Other names may be trademarks of their respective owners.

---

Reviewed and curated with the help of AI.
