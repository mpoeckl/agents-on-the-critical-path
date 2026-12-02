# ADR-0014: Signed images delivered by GitOps pull

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P03, P11, P13 |

## Context

Software reaches the local zone from outside: container images, model packages and configuration. Pushing deployments into the local zone from a cloud pipeline would require an inbound path and broad credentials. Tampered images or models are a supply-chain risk.

## Decision

- Images are built once in the pipeline, scanned, signed and stored in Azure Container Registry, reached from the local zone through a private endpoint.
- The local zone **pulls** its releases with Flux (GitOps extension of Azure Arc): the release is a signed OCI artifact in Azure Container Registry, or a signed commit in a Git release repository in the operator network. Flux verifies the signature of the release artefact before it applies it. No pipeline pushes into the local zone.
- Admission control in the local cluster admits only signed images from approved registries; an open-source admission controller (Kyverno in the reference implementation) verifies the image signatures, separately from the release signature.
- By default, admission policies, their trust roots, namespaces and roles come from a platform source that only the platform pipeline publishes, with its own signing key and the approval of security, applied by a cluster-scoped Flux configuration. Workload releases are applied by namespace-scoped Flux configurations, and admission refuses changes to roles and network policies from them, so that a workload release cannot change the policy that verifies it.
- Model packages are pulled from an approved registry with verified hashes and approved licences.
- A registry mirror in each data centre keeps the release artefact, the images with their signatures and the model packages of the current and the previous release. The release refers to images in that mirror, so that restarts, failover and rollback do not depend on the registry in Azure.
- The cloud zone deploys the same image digests through its pipeline with workload identity federation to Azure.
- A software bill of materials is produced for every release.

## Consequences

- The local zone controls when it takes a release.
- Signing keys and the verification policy become critical assets.
- The registry mirrors add storage and operations effort.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Push deployment from a cloud pipeline | Requires an inbound path and cluster credentials outside the local zone |
| Kubernetes API access through Azure (cluster connect) | Opens an administrative path into the local zone; not needed for releases |

---

Reviewed and curated with the help of AI.
