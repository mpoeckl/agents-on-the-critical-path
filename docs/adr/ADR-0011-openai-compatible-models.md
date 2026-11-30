# ADR-0011: Models behind OpenAI-compatible endpoints

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P02, P10, P12 |

## Context

Models are retired and replaced on a cycle of months. Data that must stay under the operator's control may only be read by models served in the local zone. Different roles (extraction, reasoning, drafting, embeddings) have different requirements. A model change can alter the behaviour of a workflow.

## Decision

- Every model is reached through an **OpenAI-compatible** HTTP interface. Chat Completions is the common denominator; features that only some servers support are not used in the local zone.
- Code refers to **model roles**, not to models. Configuration maps each role to an endpoint, a deployment or model name, an authentication mode, limits and a client profile.
- **Cloud zone:** Azure OpenAI in Microsoft Foundry, with a deployment type whose data processing boundary meets the requirements, for example a Data Zone deployment in the EU.
- **Local zone:** open-weight models with approved licences, served on the operator's GPUs. The baseline is **Foundry Local on Azure Local**, generally available for inference since November 2026. vLLM on Azure Local virtual machines with GPU passthrough is an optional fallback profile operated by the operator; it is required where the selected GPU is in preview for GPU node pools. Each profile is qualified for a model role through the evaluation gate ([model serving profiles](../08-azure-architecture.md#model-serving-profiles)).
- A model change, including a new version behind an unchanged deployment, is a configuration change that passes the evaluation gate on the same cases before it goes live ([evaluation and governance](../14-evaluation-and-governance.md#145-release-gate)). Deployments are pinned to a model version where the platform allows it.

## Consequences

- A model or its serving profile changes without code changes, once it passes the client profile tests of its role and the evaluation gate on that profile.
- Smaller models suffice for many steps because calculations and rule checks are deterministic.
- Local model quality must be evaluated per role and language before go-live.
- A model register tracks each model with source, licence, pinned version, evaluation results and retirement date.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Cloud models for all roles | Not permitted for data that must stay under the operator's control |
| Provider-specific SDK features (stored threads, server-side tools) | Not portable to local serving; would store state outside the solution |
| KAITO on AKS enabled by Azure Arc | Preview on Azure Local at the time of writing, with a narrower GPU support list |

---

Reviewed and curated with the help of AI.
