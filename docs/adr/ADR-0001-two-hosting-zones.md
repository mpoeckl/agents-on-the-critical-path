# ADR-0001: Two hosting zones by data class

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P02, P03, P10 |

## Context

The solution reads data of different classes. Some classes may be processed in a public cloud region with suitable controls; others must be processed, stored and logged only in the operator's own data centres. The exchange with external partners, for example suppliers and service providers, benefits from managed internet-facing services. Agents and the language models behind them are useful only if they can read the sensitive classes.

## Decision

The solution runs in two hosting zones:

- The **local zone** runs on Azure Local in the operator's data centres and processes all data classes. It hosts every building block that processes data which must stay under the operator's control: workflows and agents, deterministic services, retrieval, local model endpoints, the decision service, the operational store, the decision log, the system-of-record connectors, the action executor and the boundary gateway.
- The **cloud zone** runs in an Azure region and processes only data classes released for the cloud. It hosts the partner exchange, the intake and screening of partner messages, cloud model endpoints for released data, the exchange store, the exchange queues and the notification service.

A building block runs in the cloud zone only if every data item it processes is released for the cloud.

## Consequences

- Sensitive data, the models that read it, decision state and logs stay in the operator's data centres.
- Two platforms must be operated. One application model ([ADR-0003](ADR-0003-one-application-model.md)) and GitOps limit the difference to the platform layer.
- Local inference needs GPU capacity in the operator's data centres, a fixed cost.
- The zone boundary needs explicit controls ([ADR-0012](ADR-0012-release-contract.md)).
- Partner channels can receive sensitive content by mistake. The intake diverts detected content before the solution reads it, but the channel itself (for example a mailbox) has received it; that residual exposure needs an explicit acceptance.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Single zone in the operator's data centres | Internet-facing partner exchange would have to be built and operated on premises; no managed services for it |
| Single zone in a public cloud region | Not permitted for data classes that must stay under the operator's control |
| Sovereign or partner cloud for all data | Depends on national offerings and their qualification; can replace the cloud zone where available, but not the local zone for the most sensitive classes |

---

Reviewed and curated with the help of AI.
