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
- Code refers to **model roles**, not to models. Configuration maps each role to an endpoint, a deployment or model name, an authentication mode and limits.
- **Cloud zone:** Azure OpenAI in Microsoft Foundry, with a deployment type whose data processing boundary meets the requirements, for example a Data Zone deployment in the EU.
- **Local zone:** open-weight models with approved licences, served on the operator's GPUs. The baseline is **Foundry Local on Azure Local**; its general availability was announced in November 2026 while parts of the documentation still listed it as preview. The generally available fallback is vLLM on Azure Local virtual machines with GPU passthrough, which keeps the same models and interface.
- A model change is a configuration change that requires the evaluation to be repeated on the same cases before it goes live ([evaluation and governance](../14-evaluation-and-governance.md)).

## Consequences

- A model or its host changes without code changes.
- Smaller models suffice for many steps because calculations and rule checks are deterministic.
- Local model quality must be evaluated per role and language before go-live.
- A model register tracks each model with source, licence, version, evaluation results and retirement date.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Cloud models for all roles | Not permitted for data that must stay under the operator's control |
| Provider-specific SDK features (stored threads, server-side tools) | Not portable to local serving; would store state outside the solution |
| KAITO on AKS enabled by Azure Arc | Preview on Azure Local at the time of writing, with a narrower GPU support list |

---

Reviewed and curated with the help of AI.
