# Architecture decision records

Each record states the context, the decision, its consequences and the alternatives considered. All records have the status **Proposed** until an adopting organisation accepts them for its own design.

| ADR | Title |
| --- | --- |
| [ADR-0001](ADR-0001-two-hosting-zones.md) | Two hosting zones by data class |
| [ADR-0002](ADR-0002-local-zone-initiates.md) | The local zone opens every connection |
| [ADR-0003](ADR-0003-one-application-model.md) | One application model in both zones |
| [ADR-0004](ADR-0004-agents-inside-workflows.md) | Bounded agents inside deterministic workflows |
| [ADR-0005](ADR-0005-deterministic-core-first.md) | Deterministic core and rules-only flow first |
| [ADR-0006](ADR-0006-people-commit.md) | People commit; hand-off and read-back |
| [ADR-0007](ADR-0007-non-binding-actions.md) | Non-binding actions through a separate executor |
| [ADR-0008](ADR-0008-version-bound-approvals.md) | Version-bound approvals |
| [ADR-0009](ADR-0009-decision-log.md) | Decision log with audit records apart from evidence content |
| [ADR-0010](ADR-0010-one-sql-engine.md) | One SQL engine family in both zones |
| [ADR-0011](ADR-0011-openai-compatible-models.md) | Models behind OpenAI-compatible endpoints |
| [ADR-0012](ADR-0012-release-contract.md) | Schema validation and release check at the zone boundary |
| [ADR-0013](ADR-0013-local-workload-identity.md) | Workload authentication in the local zone |
| [ADR-0014](ADR-0014-gitops-signed-images.md) | Signed images delivered by GitOps pull |
| [ADR-0015](ADR-0015-tiered-test-environment.md) | Tiered test environment for the local zone |
| [ADR-0016](ADR-0016-site-adapters.md) | One deployment model with site adapters for the local zone |

New records use the same structure: context, decision, consequences, alternatives considered.

---

Reviewed and curated with the help of AI.
