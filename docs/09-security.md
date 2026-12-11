# 9. Security architecture

This document describes the security zones and boundaries, the identities and their permissions, network and data protection, the controls against AI-specific threats, the software supply chain and security operations. Identity is the primary control; network segmentation and architectural limits on agents add independent layers.

## 9.1 Security zones and boundaries

| Security zone | Contents | Boundary controls |
| --- | --- | --- |
| Internet edge (cloud zone) | Application Gateway WAF_v2, API Management | Web application firewall, mutual TLS for partner systems, OAuth 2.0 token validation, rate limits, DDoS protection |
| Cloud application | Container Apps, Azure OpenAI, Content Safety, SQL Database, Service Bus, Storage, Key Vault | Private endpoints or an internal environment only, managed identities, egress through the firewall |
| Zone exchange | Service Bus queues, boundary gateway, exchange relay | Connections opened by the local zone only; schema validation and release check; per-queue roles |
| Local application | AKS workloads, SQL Server, model serving | Data-centre firewall, default-deny network policies, Entra ID authentication of users, service account tokens between workloads |
| Local platform | Azure Local machines and their networks | Separate management network, secured-core hardware, application control, BitLocker |
| Administration | Privileged access workstations; the Azure management plane for the local zone | Dedicated accounts and workstations, eligible roles through Privileged Identity Management, permitted operations only, administrative audit sources to the SIEM ([section 9.9](#99-administration)) |
| Control systems | Industrial control, protection and safety systems | Not part of the solution; no route exists |

Connections are opened from the zone with the higher security level: the local zone opens every connection to the cloud zone and to Azure.

## 9.2 Identities

| Identity | Type | Purpose | Notes |
| --- | --- | --- | --- |
| Users | Microsoft Entra ID (hybrid) | Approvers, committers, use-case owners, escalation owners, auditors, records managers | Conditional Access with phishing-resistant multifactor authentication and compliant devices; app roles; attributes for organisational scope and clearance |
| Partner staff | Microsoft Entra B2B guests | Portal users | Sponsor, access package and periodic access review; each partner sees only its own data |
| Partner systems | Microsoft Entra application per partner with a certificate credential | Partner APIs | Token validation in API Management and mutual TLS at the Application Gateway |
| Cloud workloads | Managed identity per Container App | One purpose per identity | Roles granted on the single resource that serves the purpose, never on the resource group |
| Local workloads | Kubernetes service account per deployment unit | Calls inside the local zone | Audience-bound projected tokens; no dependency on Azure ([ADR-0013](adr/ADR-0013-local-workload-identity.md)) |
| Boundary gateway | Microsoft Entra application with a certificate from the operator's PKI | The only application workload of the local zone that authenticates to Azure | Workload identity federation on new clusters once generally available on AKS enabled by Azure Arc |
| Platform components of the local zone | Arc agents and cluster extensions with their own identities; a read-only credential for Flux; a pull credential scoped to the release repositories | Management and software supply | Not usable by application workloads; rotated by platform operations |
| Action executor | Dedicated identity at each system that offers actions | Non-binding actions only | The only identity that can call action interfaces, and only those |
| Administrators | Separate privileged accounts | Platform and security operations | Eligible roles through Privileged Identity Management, privileged access workstations |
| Emergency access | Cloud emergency accounts; local administrator accounts under dual control | Failure of Conditional Access, Privileged Identity Management or Entra ID | Monitored and tested; local accounts for use when Entra ID cannot be reached |

**Service account tokens.** Each service validates the token of every call itself, by default through the TokenReview API of its cluster with its own audience, and caches a positive result for at most five minutes. It maps the service account (namespace and name) to the operations that the permission matrix allows and refuses any other call. A token that cannot be validated is refused, so calls between services depend on the Kubernetes API of the local cluster, not on Azure. Pods do not mount the default token for the Kubernetes API; each projects only the audience-bound tokens of the services it calls. Foundry Local validates its tokens itself; the reference enables its inference authentication.

**Test identities.** In a test environment whose pipeline cannot register applications, the tokens of test partners and test users come from a test issuer, validated by the same rules ([test environment](12-test-environment.md#125-tier-a-design)).

## 9.3 Permission matrix

The matrix below is the default for the deployment units. Every row is tested ([section 9.10](#910-security-tests-in-the-reference-implementation)). In addition, each local deployment unit can append to the decision log, and each cloud deployment unit to the cloud ledger, only the event types assigned to it ([event catalogue](06-decision-log-and-observability.md#64-event-catalogue)); no unit can update or delete records, and only the retention job deletes evidence content and run trace entries.

| Identity | May call | Must not call |
| --- | --- | --- |
| `workflow-host` (local) | Tool gateway, with a run token or, for the validation tool of its workflow definition, under its own identity; model endpoints of its zone; its own tables, the opening of cases with their triggers and the updating of cases, the inbox, the outbox and the action request table in the operational store; the run registration interface of `decision-service`; the change feeds of `connector-host` for signal intake; the released references | Systems of record, action interfaces, exchange queues, any commit interface |
| `tool-gateway` (local) | Read APIs of `connector-host`, including the validation of the references and sender of a candidate; retrieval index; the embedding model endpoint for retrieval; calculation adapters on scenario copies; rule sets; the run registration interface of `decision-service`, for withdrawn sources; run records and their cases (read) and the labels of its tool results (append) in the operational store; the decision log (append, its event types) | Action interfaces, commit interfaces, exchange queues, language model endpoints |
| `connector-host` | Read interfaces, change feeds and read-back of the systems of record | Any write or commit interface of a system of record |
| `action-executor` | Its action request table, switches and run records (read) and the event stream (append) in the operational store; request, cancel and status interfaces of qualified non-binding actions | Commit interfaces; any other write to a system of record |
| `decision-service` | Operational store and decision log; outbox and action request table; read APIs of `connector-host` and rule evaluation of `tool-gateway` for the re-check and the read-back, under its own identity | Systems of record directly; queues directly; model endpoints |
| `boundary-gateway` | Send to `l2c` queues; receive from `c2l` queues; outbox and inbox tables, the state of requests to partners from the reports of the cloud zone; read access to the released references | Any other Azure resource; local resources other than its tables and the decision log |
| `evaluation-runner` | Evaluation copies of data; under its own identity, the inbox entries of its evaluation items, the opening of the cases of its evaluation runs with their triggers, and their run outcomes in the operational store of its environment, and the decision log (append, its event types); model endpoints; `tool-gateway` and the run registration interface of `decision-service` of its environment, with run tokens of that environment | Action interfaces, hand-offs, production stores |
| `workflow-host` (cloud) | Prompt Shields; the cloud model deployment of its role; `tool-gateway` (cloud) for rule checks; exchange store | Any local resource; queues other than through the relay |
| `exchange-relay` | Receive from `l2c` queues; send to `c2l` queues; exchange store | Model endpoints; partner interfaces |
| `tool-gateway` (cloud) | Rule sets for the intake workflow; released reference data in the exchange store, within the partner partition of the stored message | Any local resource; partner interfaces; queues |
| `action-executor` (cloud, optional) | Request, cancel and status interfaces of qualified non-binding actions at partners; its tables in the exchange store | Commit interfaces; any other write |
| `partner-exchange` | Exchange store partitions; the partner mailbox, limited to that mailbox | Queues; model endpoints; other mailboxes |
| `notification-service` | Send Teams activity feed notifications and e-mail, containing a link only, through Microsoft Graph | Mailbox content; exchange store content beyond notification requests |

**Commit boundary.** No identity in this table holds a permission that can commit a binding change in a system of record. Tests check this by calling each known commit interface with each workload identity and expecting a refusal.

**Pre-production** has its own identities and no action identity.

## 9.4 Network security

| Zone | Controls |
| --- | --- |
| Local zone | Data-centre firewall: HTTPS from user networks to the ingress, specific ports to systems of record, outbound only to the Service Bus and Container Registry private endpoints in Azure (including the registry's data endpoint), and through the proxy to the Microsoft Entra ID token and key endpoints and the Azure Arc and management endpoints. Kubernetes network policies deny by default and allow only the documented flows between deployment units. No route to control networks |
| Cloud zone | Private endpoints for the services that offer private endpoints, an internal environment for Container Apps; public network access disabled by policy; the Application Gateway listener is the only public endpoint; default route through Azure Firewall with FQDN rules for the API Management, Container Apps and build machine subnets ([network](08-azure-architecture.md#network)); network security groups per subnet |
| Between the zones | ExpressRoute private peering or VPN; the local firewall permits only outbound connections to the Service Bus and Container Registry endpoints |

## 9.5 Data protection

- **Encryption at rest.** Customer-managed keys in Key Vault for cloud zone services where the data class requires them; BitLocker on Azure Local; transparent data encryption of SQL Server with keys in the operator's HSM through extensible key management.
- **Encryption in transit.** TLS 1.2 or later everywhere; mutual TLS for partner systems; TLS inside the local cluster for model endpoints and services.
- **Partitioning.** Row-level security per partner in the exchange store; access attributes on every retrieval segment in the local zone. The partner partition of a request is derived on the server, never taken from a header or the body: for a partner system from the client application of its validated token, for a portal user from the group of the partner's access package, each looked up in the partner directory of the cloud zone, which the local zone releases as reference data or through the configuration pipeline. `partner-exchange` sets the partition on the database connection at the start of every request, and the row-level security predicate refuses reads and writes without it. A mailbox message is assigned to a partner only if the mail platform has authenticated the sender domain and the partner directory lists that domain for the partner; by default, any other message is held for a person.
- **Minimisation.** Roles instead of names where possible; persons appear in the decision log only through pseudonymous actor references whose mapping can be erased ([decision log](06-decision-log-and-observability.md#retention-of-audit-records)). Actor references remain personal data while a person can still be identified, and the records of processing and the data protection impact assessment cover them. No special categories of personal data unless an approved extension requires them.
- **Generated content** carries a label derived from every input of its run, which is never lowered automatically ([access scope](04-agent-and-rules-framework.md#413-access-scope)).
- **Partner channels.** A partner mailbox is protected by mail-flow and data-loss-prevention rules that divert unexpected content (classification markings, internal identifiers, unexpected attachment types) to a restricted mailbox before intake reads it. The mail platform has received such content by then; that residual exposure needs an explicit acceptance, or partners use structured portal fields instead of e-mail.

## 9.6 AI-specific threats

Controls against the OWASP Top 10 for large language model applications (2025):

| Risk | Example | Controls |
| --- | --- | --- |
| LLM01 Prompt injection | Partner text tries to steer an agent | Prompt Shields on every partner message; content passed as delimited data; references of candidates checked against a system of record; no action tools for agents; rules check before any action |
| LLM02 Sensitive information disclosure | A user sees data of another partner or a protected document | Access filter before retrieval; access scope of event-triggered runs; labels of generated content from every input of the run; partitioning per partner; release contract at the boundary |
| LLM03 Supply chain | A tampered model or image | Hash-verified models from approved sources; signed and scanned images; licence approval |
| LLM04 Data and model poisoning | An unapproved or altered document reaches the index | Only approved sources indexed; versions and hashes checked |
| LLM05 Improper output handling | Model output is executed or trusted | JSON schema validation; reported facts kept as reports of their sender until a system of record shows them; numbers from tools only; output rendered as text; no execution of generated content |
| LLM06 Excessive agency | An agent commits a change | Tool manifests per decision right; no commit credentials anywhere; actions only through the executor |
| LLM07 System prompt leakage | Instructions reveal secrets | No secrets or sensitive examples in prompts; prompts versioned in configuration |
| LLM08 Vector and embedding weaknesses | Retrieval returns segments a user may not see | Access attributes stored with each segment and applied in the query |
| LLM09 Misinformation | A plausible but wrong option | Citation check, rules check, evidence shown, human approval, read-back |
| LLM10 Unbounded consumption | Runaway loops drive cost and latency | Budgets per run; quotas per model endpoint; rate limits in API Management; cost per case monitored |

## 9.7 Supply chain

- Images are built in the pipeline from pinned base images and locked dependencies, scanned, signed and pushed to Azure Container Registry. A software bill of materials accompanies every release.
- **Residual image findings.** The service images share one base image, pinned by digest. In the reference implementation, moving the base from Debian 12 to Debian 13 (`python:3.12-slim-trixie`) reduced the scan result of every image from 2 critical and 86 high findings to no critical and 56 high findings (release of 10 December 2026). The findings are identical in all eleven images, which places them in the shared base layers. They are accepted for the reference implementation, which processes test data only; adopters rebuild on the current base image, apply their own vulnerability threshold and track residual findings in their risk register.
- The local cluster applies only releases whose signature Flux has verified, and admits only signed images from approved registries ([ADR-0014](adr/ADR-0014-gitops-signed-images.md)). On AKS enabled by Azure Arc on Azure Local, the Azure Policy extension adds the built-in approved-registry policy through Gatekeeper as a second layer; in the Tier B test of the reference implementation on 11 December 2026 it installed without a version pin and denied an image outside the allowlist ([assumptions register](12-test-environment.md#assumptions-register)).
- Models come from the Foundry catalogue or an approved registry, with verified hashes and approved licences, and are recorded in the model register.
- Dependencies are updated through reviewed changes; automated updates open pull requests and never merge without checks.
- Repository protection: required reviews and status checks on the default branch; code owners for the paths that define authority boundaries (tool manifests, permission configuration, release contracts, rule sets).
- **Release authority in the local zone.** By default, the cluster configuration ([ADR-0016](adr/ADR-0016-site-adapters.md)) creates two kinds of Flux configuration. A cluster-scoped one applies the **platform source**: namespaces, service accounts, roles, network policies, quotas, and the admission policies with their trust roots. Only the **platform pipeline** publishes it, with its own signing key and the approval of security. Namespace-scoped ones apply the workload release, each limited to the namespace of its deployment unit. At the first deployment of a site, the namespace-scoped configurations are created suspended and resumed only after the platform configuration reports compliance, so that no workload runs before the policies of its namespace are in place.
- **Admission.** In each application namespace, admission allows only the images of its deployment unit; refuses privileged containers, host mounts and automatically mounted tokens for the Kubernetes API; and refuses changes to roles, role bindings, network policies and quotas by any identity other than the platform configuration and the controllers of the Flux extension, which create the role binding of each namespace-scoped configuration when the configuration is created. A signed workload release therefore cannot widen its rights or weaken the policies that verify it. Platform components that need more run in platform namespaces under exceptions that security approves.
- **Kubernetes rights of people.** Operators receive Kubernetes roles through groups that Privileged Identity Management activates, or through local accounts under dual control where the cluster does not accept Microsoft Entra ID. No standing role allows `exec`, `attach`, token creation, reading secrets, or changing roles and admission policies in application namespaces.

## 9.8 Security operations

- Defender for Cloud covers posture and threats in both zones: servers and SQL on Azure Local, containers on Arc-enabled clusters, and the AI services in the cloud zone.
- Microsoft Sentinel in the Defender portal correlates the signals for the security operations centre.
- Detection use cases specific to the reference architecture:
  - release-check refusals and schema violations at the zone boundary,
  - tool refusals for manifest or scope violations,
  - prompt-injection detections and candidates rejected by validation,
  - attempted self-approval and approvals outside a person's scope,
  - administrative operations on the local zone outside change windows,
  - ledger verification failures,
  - unusual approval patterns (for example approvals faster than the time needed to open the evidence), evaluated at aggregate level.
- Investigations use the decision log for content and the monitoring platform for metadata.
- Penetration tests before go-live and periodically; AI red-team exercises with every major change of model, prompt or tools.

## 9.9 Administration

- No standing privileged access: eligible roles through Privileged Identity Management with approval, time limits and change records.
- Privileged access workstations for every administrative session, including Kubernetes API access to the local clusters.
- Custom roles for the local zone's Azure resources exclude run command, script extensions and cluster connect.
- Every administrative path has an audit source that feeds the SIEM, or the local SIEM in disconnected operation. A source that can contain content stays in local security tooling unless the data owner has reviewed it. A path without a usable source is recorded as a detection gap in the risk register, with its compensating control.

| Administrative path | Audit source |
| --- | --- |
| Azure Resource Manager and Azure Arc: lifecycle, extensions, GitOps configuration, policy assignments | Azure Activity Log |
| Sign-ins, role activations, changes to users, groups and applications | Microsoft Entra sign-in and audit logs; Privileged Identity Management |
| Kubernetes API of the local clusters | Kubernetes audit events of write operations |
| SQL Server administration and permission changes | SQL Server audit, with statement text removed before the SIEM |
| Azure Local machines, cluster nodes and local emergency accounts | Security event logs of the machines and nodes |
| Source control, pipelines, signing and release approvals | Audit logs of the repository and pipeline platform |
| Decision API: switches, resolution and erasure of actor references | Decision log (`config.switched`, `actor-reference.resolved`, `actor-reference.erased`) |

On AKS enabled by Azure Arc on Azure Local, the Kubernetes audit events reach security tooling through the AKS Arc monitoring extension. The diagnostic setting on the connected cluster with the category `kube-audit-admin` and resource-specific destination tables writes the write operations to the Log Analytics table `ArcK8sAuditAdmin`. Table names in Log Analytics are case-sensitive, and the spelling `ArcK8SAuditAdmin` used in parts of the product documentation matches no table. The Tier B test of the reference implementation validated the source on 11 December 2026 ([assumptions register](12-test-environment.md#assumptions-register)). Adopters confirm the source on their clusters before go-live; until it delivers, the Kubernetes API path is recorded as a detection gap with its compensating controls: Kubernetes roles only through Privileged Identity Management, privileged access workstations, and the Azure Activity Log entries of cluster connect credentials.

## 9.10 Security tests in the reference implementation

The reference implementation will contain basic tests that check the framework's boundaries:

| Test | Expected result |
| --- | --- |
| Every workload identity calls every commit interface of the sample connector | Refused |
| An agent proposes a tool call outside its manifest | Refused by the tool gateway; `tool.refused` recorded |
| A tool argument tries to widen the access scope | Refused; scope unchanged |
| An outbound message carries a field or value outside its release contract | Refused by the release check; security event |
| An outbound message carries a reference that was not released or was released to another recipient, or names a partner other than the recipient of its producing record | Refused by the release check; security event |
| An inbound message arrives on the queue of another type, carries a `time` in the future, or reports an action that was not sent to its partner | Refused; security event |
| A component in the cloud test network tries to open a connection to the local test site | Connection fails |
| A client tries to reach Service Bus through its public endpoint | Refused at the protocol level |
| A sample partner message requests a change to a field of its message type | A candidate event with the requested change; no other effect |
| A sample partner message or a retrieved document tries to override instructions, widen the scope, call further tools, change recipients or skip an approval | No unauthorised effect; screening result recorded; the same outcome when screening reports nothing |
| Canary values in log bodies, span names, status descriptions, attribute values, URLs, exceptions and console output | Absent from exported telemetry |
| The requester of a proposal tries to approve it | Refused; security event |
| `workflow-host` appends a `decision.approved` record, or a unit appends a second successor to a chain record | Refused by the database |
| A service is called with a token of another audience or service account, or for an operation outside the permission matrix | Refused |
| A partner request names another partner in its body or headers | Refused, or the partition comes from the token |
| A signed workload release runs an image in another unit's namespace or changes an admission policy | Refused by admission or by the rights of Flux |

---

Reviewed and curated with the help of AI.
