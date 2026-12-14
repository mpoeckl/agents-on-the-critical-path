# 12. Test environment

The local zone runs on Azure Local, which requires validated physical hardware in the operator's data centres. Development teams still need a test environment for the local zone that can be created from code, run on demand and used in continuous integration. This document answers whether Azure Local can run in Azure, compares the options, recommends a tiered test strategy with a cloud-only test site as the default, and describes how to prepare a test subscription.

Product status, prices and limits in this document were checked in November 2026. Prices are indicative list prices in US dollars; check the [Azure pricing calculator](https://azure.microsoft.com/en-us/pricing/calculator/) before planning.

## 12.1 Can Azure Local run in Azure?

Only for evaluation, and without support:

- Microsoft documents a [virtual deployment of Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/deploy/deployment-virtual?view=azloc-2611) for educational and demonstration purposes only; Microsoft Support does not support virtual deployments. [Nested virtualisation is not supported in production](https://learn.microsoft.com/en-us/azure/azure-local/manage/enable-nested-virtualization?view=azloc-2607); production requires validated physical hardware.
- The Azure Arc Jumpstart scenario [LocalBox](https://jumpstart.azure.com/azure_jumpstart_localbox/getting_started) deploys a nested two-node Azure Local instance into one Azure virtual machine (Standard_E32s_v6, 32 vCPUs of quota). It includes the Arc resource bridge, Azure Local VMs, logical networks, a custom location and an AKS enabled by Azure Arc cluster, and optionally SQL Managed Instance enabled by Azure Arc. Jumpstart scenarios are [intended for evaluation, training and demonstration, not for production](https://jumpstart.azure.com/faq), and Jumpstart was in maintenance mode at the time of writing.
- A nested deployment has **no GPU**: Azure GPU virtual machine sizes do not support nested virtualisation (for example the [NC A100 v4 series](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/gpu-accelerated/nca100v4-series)). It also gives no performance fidelity and takes several hours to deploy, so it does not suit continuous integration.
- No official Azure Local or AKS Arc simulator was found.

Azure Local therefore cannot run in Azure in any supported configuration. A nested deployment is useful for periodic platform validation, not as the everyday test environment.

## 12.2 What the test environment has to verify

The workload, not the platform, changes with every commit. The everyday test environment must therefore verify the contract between the workload and its platform:

| Verified continuously | Verified less often, on Azure Local |
| --- | --- |
| The same images run with configuration-only differences | AKS enabled by Azure Arc lifecycle: creation, upgrade, node pools |
| Delivery by GitOps (Flux) and admission by Azure Policy | Azure Local VMs, logical networks, the Arc resource bridge |
| Service account tokens and secrets; the gateway's certificate credential where the test environment can register the gateway's application, otherwise its workload identity ([section 12.5](#125-tier-a-design)) | GPU passthrough and GPU node pools; Foundry Local as an extension |
| The OpenAI-compatible model contract, including tool calling and structured output | SQL Server on Azure Local VMs |
| SQL features: ledger tables, vector data type, full-text search | Performance, capacity and availability |
| Zone exchange over private endpoints with outbound-only networking | Disconnected operation |
| Behaviour when the link fails, and recovery afterwards | Azure Local updates and their effect on the workload |
| The security boundaries of [section 9.10](09-security.md#910-security-tests-in-the-reference-implementation) | Cold start from the registry mirror with the Azure registry unreachable |

## 12.3 Options

| Option | Fidelity to AKS on Azure Local | Indicative cost (USD) | Time to ready | Continuous integration | Support status |
| --- | --- | --- | --- | --- | --- |
| Nested Azure Local (LocalBox, the virtual deployment or [MSLab](https://github.com/microsoft/MSLab)) | Highest available in Azure for the platform; no GPU, no performance | About 3.6 to 4.0 per hour for the host VM with Windows licence (East US to West Europe), plus disks | 5 to 6 hours | No | Evaluation only |
| K3s on Azure VMs in an isolated site network, [connected to Azure Arc](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/quickstart-connect-cluster) (the pattern of [ArcBox DevOps](https://jumpstart.azure.com/azure_jumpstart_arcbox/DevOps)) | Medium to high for the workload and the Arc extension contract; none for the Azure Local platform | About 0.40 per hour per D8s_v6 node, plus network | Tens of minutes | Yes | Arc supports [CNCF-conformant clusters including K3s](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/validation-program); no explicit statement on clusters in Azure VMs; treat as a test pattern |
| AKS Edge Essentials on a Windows VM, connected to Arc | Medium; Microsoft distribution; workload identity limited | Windows VM with nested virtualisation | About an hour | Possible | [In support](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/edge-essentials/aks-edge-system-requirements) |
| AKS in Azure, connected to Arc | Medium; managed control plane and Azure-native identity can hide gaps in the local identity design | About 0.40 per hour per CPU node; GPU pools extra | Minutes | Yes | Generally available; the documented cloud path for evaluating [Foundry Local agents and tools](https://learn.microsoft.com/en-us/azure/azure-arc/agents-tools-foundry-local/quickstart-edge-rag) |
| Azure Container Apps | Low: no Kubernetes API and no Arc extension contract | Consumption based | Minutes | Yes | Generally available; right for the cloud zone, not as a stand-in for the local zone |

## 12.4 Recommended strategy: test tiers

| Tier | Cadence | Environment | Verifies | Indicative cost (USD) |
| --- | --- | --- | --- | --- |
| 0 Inner loop | Every change on a developer machine | Containers: the [Service Bus emulator](https://learn.microsoft.com/en-us/azure/service-bus-messaging/overview-emulator), a [SQL Server 2025 container](https://mcr.microsoft.com/en-us/artifact/mar/mssql/server/about), a small model on CPU | Application logic, rules, protocol, decision log; the separation of the zones by database and database login, with one emulator namespace; not Entra ID identities or networking (the emulator has no Entra ID or network integration), so queue rights per identity are verified in Tier A | None beyond the workstation |
| A Test site (default) | Every pull request | The `cloud` site adapter ([ADR-0016](adr/ADR-0016-site-adapters.md)): K3s on Azure VMs in an isolated site network, connected to Azure Arc, with the cloud zone in a test resource group ([section 12.5](#125-tier-a-design)) | The workload contract, identity, GitOps, policy, the model contract, the zone exchange over private endpoints, outbound-only networking, link failures, the security tests | About 0.5 per hour for a `lean` run (one D8s_v6 node at about 0.40 and a NAT gateway); `fidelity` runs cost more (several nodes, Azure Firewall, VPN gateways). The platform group is a separate monthly cost ([section 12.8](#128-risks-and-limits)) |
| A+ GPU | Per release, monthly and on a model change | Tier A plus a GPU node (for example a T4 at about 0.53 per hour, or an A100 at about 3.67 per hour in East US), or Arc-connected AKS with Foundry Local for operator validation | The GPU serving path (vLLM, Foundry Local), latency of the target model family | On demand; subject to GPU quota |
| B Nested Azure Local | Per release of the reference implementation and per Azure Local release, at least monthly; before pilot milestones | LocalBox or the virtual deployment, with the `azure-local` site adapter deployed on it | The `azure-local` adapter; AKS enabled by Azure Arc lifecycle, Azure Local VMs, logical networks, Arc resource bridge, SQL on Azure Local, platform updates | About 29 to 40 per run of eight to ten hours (host VM only) |
| C Validated hardware | Pilot and pre-production | Azure Local on validated machines with GPUs, ExpressRoute private peering | Performance, GPU capacity, availability, recovery, disconnected operation, supportability | Hardware and Azure Local subscription |

The reference implementation automates Tier A with the `cloud` site adapter and deploys the `azure-local` adapter in Tier B for each of its releases. In Tier B, LocalBox or the documented virtual deployment only provides a nested Azure Local instance; the `azure-local` adapter then deploys the local zone on it, so that the code that deploys production is exercised. Tier C belongs to each adopting organisation.

In the reference implementation, Tier B uses LocalBox at a pinned commit with the repository's own host template ([`infra/tier-b`](../infra/tier-b/README.md)). The host's identity receives the deployment roles that Microsoft documents for Azure Local at resource group scope instead of Owner, the host has no public address, leaves through a NAT gateway and reaches the platform through peering and its DNS resolver, and the instance registers in `westeurope`, the European region that Azure Local supports. The subscription owner prepares the subscription once ([section 12.9](#129-preparing-a-test-subscription)), which includes the Tier B prerequisites; `/azure tier-b-up`, `/azure tier-b-status` and `/azure tier-b-down` deploy, follow and remove a run, and every run ends with its removal.

After LocalBox reports `deployed`, `/azure tier-b-site-up <run> <release version>` checks read-only prerequisites, creates the Azure Local adapter resources with the cluster configuration disabled, stages the operator secrets through Azure Arc cluster connect and applies the shared platform configuration with the workload releases suspended. Once the `platform` Flux configuration is `Compliant`, the command takes the operator's role for SQL Server: the `local-ca` issuer of the run's operator CA issues the server certificate, and a script in the repository configures the SQL login, TCP, the Windows firewall and the server certificate inside the Azure Local VM through Run command on Azure Arc-enabled servers. The command then resumes the workload releases and succeeds when every Flux configuration is `Compliant`; a rerun skips the steps that are complete. At an eligible deadline it writes a continuation marker for automatic dispatch, or prints the continuation command when marker dispatch is unavailable. The gateway uses workload identity because the test pipeline cannot register an application. Workload identity on AKS enabled by Azure Arc is a preview feature that must be enabled when the cluster is created, so Tier B does not exercise the default certificate credential.

The reference Tier B run ID is `r13b0a1`, with release `7bcbe12-845`; the
site update was resumed by automatic continuation on 13 December 2026.
End-to-end run
`te1b10a` passed all 27 Tier A checks on 14 December 2026. The Tier B
continuation mechanism may resume a host or site command at most four times,
skipping completed stages. It requires valid Azure state and progress evidence,
no conflicting Azure operations run and no duplicate owner comment. When the
workflow or Azure evidence does not permit dispatch, it stops rather than
retrying blindly.

The 00:00 UTC nightly stop applies to regular virtual machines, including Tier A
node VMs. It does not stop the Tier B host or nested Azure Local site. Tier B
commands therefore have no host-nightly-stop preflight or site-near-midnight
warning.

## 12.5 Tier A design

![Cloud-only test site for the local zone](images/test-environment.svg)

| Resource group | Lifetime | Content |
| --- | --- | --- |
| Platform | Persistent | Service Bus Premium with a private endpoint; Container Registry Premium with a private endpoint and the build machine; Key Vault with a private endpoint for test credentials, standing in for the operator's PKI and secret store; private DNS zones and the DNS Private Resolver, whose inbound endpoint is the DNS server of the site networks; Log Analytics; optionally Azure Firewall with explicit proxy and a VPN gateway pair for `fidelity` runs |
| Cloud zone (test) | Persistent or per run | Container Apps environment in the cloud test network, Azure SQL Database with a private endpoint, Azure OpenAI deployments, Content Safety, Application Gateway WAF_v2 and API Management for the partner path; the cloud test network is peered with the platform network |
| Site | Per run | Site virtual network, network security group, route table, K3s virtual machines without public addresses |

The groups can be one resource group with one deployment stack per layer: the persistent platform layer, the cloud zone layer and one stack per run. The deployment commands take the resource group of each layer as a parameter, so that adopters can use separate groups.

Rules for the test site:

- **Same manifests and cluster configuration.** The test site uses the same base manifests, overlays and cluster-configuration module as Azure Local; site values come from the site contract ([site adapters](13-deployment-and-operations.md#site-adapters-for-the-local-zone)). The test environment signs the platform source with its own key, used by the same build machine; production separates the platform pipeline and its identity ([supply chain](09-security.md#97-supply-chain)).
- **Same extensions and credentials.** Flux, Azure Policy and Azure Monitor are installed on the Arc-connected K3s cluster. The boundary gateway uses the same certificate credential as in production where the test environment can register the gateway's application (once per test environment, by an administrator with directory rights; the pipeline creates the certificate in Key Vault and the administrator adds its public part to the application). Where the pipeline cannot register applications, the Tier A test site enables the workload identity switch of the `cloud` adapter for the gateway, and the certificate path is verified only where an application is registered. Tier B also uses the workload identity path because its test pipeline cannot register an application. Workload identity and the Secret Store extension are generally available for Arc-enabled Kubernetes but in preview on AKS enabled by Azure Arc; the `cloud` and `azure-local` adapters can enable workload identity at cluster creation to test the future path, while the shared layers do not use it ([ADR-0013](adr/ADR-0013-local-workload-identity.md)).
- **Test identities.** Where the pipeline cannot register applications, tokens of test partners and test users come from test issuers; API Management and the services validate them by the same rules as tokens of Microsoft Entra ID. The signing key of test partners is a test credential in Key Vault. The signing key of test users is a key pair that a script generates on the site node for each run: decision-service reads the public key from a file, accepts it only in the Tier A environment and refuses to start with it in any other environment, the private key is available only to the Tier A test jobs, and both disappear with the site. Each test person of a run has its own subject, so that the approver of a proposal is never its requester.
- **Same network policy engine and ingress.** K3s is installed without its default ingress controller and network policy implementation; the test site uses the same network policy engine (for example Calico) and the same Gateway API implementation as the production cluster.
- **No hidden Azure identity.** Pods cannot reach the instance metadata endpoint of the virtual machines, so that no component silently uses an Azure managed identity that the local zone would not have.
- **Same data features.** SQL Server 2025 on Linux in a container, in the developer edition that matches the production edition (Standard or Enterprise) and with the full-text search package (the standard image does not include it), provides ledger tables, the vector data type and full-text search. It does not show the limits of the production edition, the production operating system or performance: the `fidelity` profile runs SQL Server on an Azure VM with the production operating system, Windows Server 2025, and pre-production uses the production SQL Server profile.
- **Same model contract.** A small open-weight model runs on CPU with [vLLM](https://docs.vllm.ai/en/latest/getting_started/installation/cpu/) behind the same service name, path, token audience and client as production; an authenticating proxy checks the tokens as in the vLLM fallback profile ([model serving profiles](08-azure-architecture.md#model-serving-profiles)). [Ollama](https://docs.ollama.com/api/openai-compatibility) has no token authentication and suits only the inner loop (Tier 0).

### Profiles of the cloud site

| Profile | Content | Use |
| --- | --- | --- |
| `lean` | One node, NAT gateway, SQL Server container, small model on CPU | Every pull request; development |
| `fidelity` | Several nodes, Azure Firewall with explicit proxy, VPN instead of peering, SQL Server on an Azure VM with the production operating system (Windows Server 2025) and the developer edition that matches the production edition | Network-fidelity runs per release and at least monthly |
| `gpu` | `lean` plus a GPU node with vLLM | Model-serving path (Tier A+) |

Adopters can deploy the cloud site into their own subscription to develop and test the local zone before Azure Local is available. Moving to Azure Local changes the site adapter and its parameter file, not the manifests or the cluster configuration.

### Isolation and cleanup of runs

- **Bootstrap inside the site.** At first boot, each machine installs K3s, connects the cluster to Azure Arc and, where the gateway uses its certificate credential, creates the gateway's certificate secret from the platform Key Vault. It uses a managed identity created for the run, limited to connecting its cluster to Azure Arc and reading the test credentials it needs (in a shared resource group, the onboarding role covers the group); pods cannot use it, because they cannot reach the instance metadata endpoint. The machines have no public address and accept no inbound management connection.
- **Proxy settings.** In the `fidelity` profile, the proxy and its bypass list apply to the nodes, the Arc agents and the workloads that call Azure. The bypass list holds the cluster, service and site address ranges, `.svc` and `.cluster.local`, the private endpoint names and the SQL Server endpoint. The `lean` profile uses the NAT gateway without a proxy. The Arc gateway is off by default, as for AKS on Azure Local; a switch of the adapter can enable it.
- **Tests inside the site.** Tests that call the Decision API run as a Kubernetes job of the `cloud` overlay and report their result outbound, for example to Log Analytics: the test job writes one content-free line per check, and the monitoring extension of the test site collects the container logs of the test namespace only.
- **One run, one set of resources.** Every resource of a run carries the run ID in its name and tags: the site resources, the Arc resource with its Flux configurations, the peerings and the role assignments of the run's identities. Queues belong to the cloud zone that serves the run: in the platform layer when runs share one cloud zone, per run when each run has its own. Runs share only the persistent layers, which deployment stacks with deny settings protect; there, the operations that runs perform, such as creating and deleting the run's peerings and role assignments, are excluded actions of the deny settings, and other changes go through updates of the stacks.
- **Cleanup.** A cleanup step runs after every run, also after a failure; after a cancellation or a timeout, when the job cannot finish it, the next run or a sweep removes what remains. It deletes the Arc resource, the run's resources in the persistent layers and the site resources. A scheduled sweep, or a sweep at the start of every run, deletes what remains of runs older than one day. Soft-deleted resources are purged at the end of a test campaign by an identity with purge rights at subscription scope, or expire after their retention period.

### Pipeline of a Tier A run

1. Deploy the site with the `cloud` site adapter and connect it to the platform network (peering or VPN) and to the cloud test network (peering).
2. Connect the cluster to Azure Arc from inside the site at first boot, through the explicit proxy in the `fidelity` profile.
3. Apply the shared cluster configuration (extensions and the Flux configurations of the `cloud` overlay).
4. Run the tests: smoke tests of every unit and model endpoint, the infrastructure checks, hello-world end to end across both zones, the security tests, the link-failure test and the ledger verification.
5. Clean up ([isolation and cleanup of runs](#isolation-and-cleanup-of-runs)), also after a failure; after a cancellation or a timeout, the next run or a sweep removes what remains.

## 12.6 Emulating the zone boundary

| Concern | Production | Test site |
| --- | --- | --- |
| Private connectivity | ExpressRoute private peering | VNet peering for continuous integration; a VNet-to-VNet VPN for `fidelity` runs |
| Outbound only | Data-centre firewall | Network security group that denies inbound traffic from outside the site's address space, explicitly also from the platform and cloud test networks; traffic between the site's machines is allowed. Peering is bidirectional at the network layer, so the security group, not the peering, enforces the direction. The test site emulates the boundary to Azure, not the access of the operator network to the ingress |
| Egress | Operator proxy and firewall; for Azure Local optionally the [private path](https://learn.microsoft.com/en-us/azure/azure-local/concepts/private-path-network-overview?view=azloc-2611) with Arc gateway and Azure Firewall explicit proxy | Azure Firewall with [explicit proxy](https://learn.microsoft.com/en-us/azure/firewall/explicit-proxy) for fidelity runs; a NAT gateway for lean runs, for the site and for the Container Apps subnet of the cloud test network |
| Arc traffic | Arc gateway for the Azure Local infrastructure; operator proxy for AKS clusters | NAT gateway (`lean`) or the explicit proxy (`fidelity`); no Arc gateway for cluster traffic, as for AKS on Azure Local |
| Access to Service Bus and Container Registry | Private endpoints over ExpressRoute; the operator's DNS forwards the service zones to the resolver | Private endpoints in the platform network; the site's DNS server is the resolver's inbound endpoint. Key Vault holds test credentials only |

**Negative tests.** A connection attempt from the cloud test network to the site must fail at the site's network security group. The two networks are peered, so the test shows that the security group refuses the attempt, not that a route is missing. Access to the [Service Bus public endpoint](https://learn.microsoft.com/en-us/azure/service-bus-messaging/private-link-service) must be refused at the protocol level, not only at the network level, because disabled public access is enforced by the service.

**Link loss.** The site's security group carries a pre-created outbound rule for the platform's private endpoints (a kill switch). The test narrows it to the address of the exchange's private endpoint and sets it to deny, so that the registry and the other private endpoints stay reachable, and confirms from the node that new connections to the exchange fail. Established connections survive a rule change, so the test then restarts the boundary gateway's container in place, which closes its connections without creating a new pod. A partner message that arrived before the fault opens a case while the kill switch is on: local work continues, the decision is queued and its notification waits in the outbox, and no `exchange.sent` record may appear; a delivery between the closing of the connections and the end of the fault fails the test. After the rule is restored, the notification is delivered exactly once. Intake is paused while the message arrives, so that the case can be attributed to it by its correlation ID; the test assumes exclusive use of the site, as every Tier A test does (one Azure operation at a time, one run per site, the partner path used only by test commands). Loss of Microsoft Entra ID is approximated with short token lifetimes; outages of DNS, of the Arc connection or of all egress are not part of the reference tests.

**Long disconnections** cannot run in continuous integration. They are approximated in Tier A with short time-to-live values and token-expiry tests, observed in a soak test in Tier B, and tested for real only on validated hardware (Tier C). Design for the documented limits ([section 8.6](08-azure-architecture.md#86-connected-and-disconnected-operation)): 30 days for Azure Local and for AKS on Azure Local, which can run [semi-connected for up to 30 days](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/connectivity-modes), and the [90-day certificate validity](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/faq) of other Arc-enabled clusters such as the cloud site. After a reconnection, Tiers B and C check that certificates were renewed, not only that agents report a heartbeat.

## 12.7 Model serving in test environments

| Purpose | Recommended setup | What it does not verify |
| --- | --- | --- |
| Every continuous integration run | A small instruct model with tool calling on CPU inside the cluster (vLLM) | GPU scheduling, real latency, target model quality |
| Quality evaluation with synthetic data | The same client pointed at a hosted open-weight model of the target family in Microsoft Foundry, by configuration only | Local serving behaviour; it crosses the zone boundary, so synthetic data only |
| GPU serving path | A GPU node on demand (Tier A+) with vLLM | Foundry Local as an Azure Local extension |
| Foundry Local operator | Arc-connected AKS in Azure with GPU nodes, as documented for evaluation | AKS on Azure Local specifics |

Use Chat Completions with tool calling as the common interface and keep model-serving manifests in environment overlays, not in the portable base.

A small model on CPU verifies the model contract, not the quality of agent output. On the reference implementation's test site, the agent output of the small CPU model failed validation, so the hello-world flow there ran through the rules-only fallback, as the design intends ([section 4.9](04-agent-and-rules-framework.md#49-the-rules-only-flow)); the agent step itself is verified by the inner-loop tests and by `/azure evaluate-agents` with a pinned model.

## 12.8 Risks and limits

| Risk | Treatment |
| --- | --- |
| Jumpstart is in maintenance mode, and LocalBox depends on hosted images (an image-hosting issue was [open](https://github.com/microsoft/azure_arc/issues/3580) at the time of writing) | Fall back to the documented virtual deployment or MSLab for Tier B |
| Tier B configures SQL Server inside the Azure Local VM through [Run command on Azure Arc-enabled servers](https://learn.microsoft.com/en-us/azure/azure-arc/servers/run-command), which is in preview | The script is idempotent and in the repository, and secrets reach the VM only as protected parameters; in production the operator configures SQL Server with its own tooling before the workload releases are resumed |
| Arc-enabled Kubernetes supports CNCF-conformant clusters and lists K3s among its [validated distributions](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/validation-program); Arc-enabled servers, and with them SQL Server enabled by Azure Arc, run on Azure VMs [for evaluation only](https://learn.microsoft.com/en-us/azure/azure-arc/servers/plan-evaluate-on-azure-virtual-machine) | The cloud site uses Arc-enabled Kubernetes only; SQL Server enabled by Azure Arc is validated in Tiers B and C; production runs on Azure Local |
| Preview features differ between generic Arc-enabled Kubernetes and AKS enabled by Azure Arc (for example workload identity) | The shared layers depend only on generally available behaviour; differences stay in the site adapter behind a switch ([ADR-0016](adr/ADR-0016-site-adapters.md)) |
| GPU quota and capacity | Request quota early; prefer small GPUs or spot capacity for Tier A+ |
| Subscription automation outside the test resource group stops regular virtual machines on a schedule at midnight UTC | The Tier B host is not in the nightly stop scope. A Tier A site whose node was stopped is removed and deployed again under a new run ID; when the automation also changed the disk type of the stopped node, the removal deletes the stack together with the connected cluster |
| Monthly cost of the persistent platform group, independent of the number of runs: Service Bus Premium (about 0.93 per messaging unit and hour, about 680 per month), DNS Private Resolver endpoints, private endpoints, Container Registry Premium, the build machine, Log Analytics ingestion, retained cloud zone test resources (Application Gateway and API Management are charged per hour while deployed), and Flux on the K3s cluster (charged per vCPU beyond a free allowance per subscription) | One shared platform group; Azure Firewall and VPN gateways (charged per hour while deployed) only for scheduled `fidelity` runs; a dated monthly estimate for the chosen region with the pricing calculator; budget alerts |
| Tier A cannot reproduce ExpressRoute specifics, Azure Local updates or disconnected operation | Tiers B and C; assumptions register below |

### Assumptions register

The cloud site cannot prove everything that production depends on. The register lists what the `azure-local` adapter and the production design assume, the source of each assumption and the tier that proves it. Each entry is maintained with its source version and date, and is reviewed with every Azure Local release.

| Assumption | Source | Proven in | Status |
| --- | --- | --- | --- |
| AKS clusters with system, application and GPU node pools deploy on a custom location and logical network from the adapter's templates | [Bicep for AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/create-clusters-bicep) | Tier B without GPU; Tier C | Passed in Tier B without a GPU pool on 10 December 2026 (Kubernetes 1.33.5, system and application pools); GPU pools open |
| SQL Server 2025 runs on an Azure Local VM enabled by Azure Arc, with an availability group across the instances | SQL Server enabled by Azure Arc and Azure Local VM documentation | Tier B for a single instance; Tier C | Single instance passed in Tier B on 10 December 2026 (SQL Server 2025 on Windows Server 2025, configured through Run command); availability group open |
| Storage and load-balancer classes of AKS on Azure Local behave as the manifests expect | AKS on Azure Local documentation | Tier B | Storage class passed in Tier B on 10 December 2026 (the volumes of the model weights and of the ledger verification were bound and used); load-balancer class passed in Tier B on 11 December 2026: the ingress gateway Service of type LoadBalancer (`istio-ingress/istio-ingressgateway`) received an address from the address range of the site's networking extension, a request from the operator network (the Tier B SQL Server VM) completed a TLS handshake with it, and a pod-network probe was reported as informational. The check waits for `arcnetworking` to be `Succeeded`, all desired MetalLB speaker and controller pods to be ready and at least one ready ingress endpoint. Readiness uses the Tier B progress stall window and the remaining command budget. Operator probes retry for up to 300 seconds with at least 20 seconds between attempts, including TLS errors. Failure reports masked pod, event, address pool, advertisement, service endpoint, Azure load balancer and SQL VM route and neighbour evidence. The final ingress verdict uses the operator node probe; pod-network refusal or timeout does not change that verdict. Networking extension `0.2.15` was validated on 14 December 2026. Each test-release stack apply re-applies the extensions and can interrupt announcements; this check does not establish continuous availability |
| Arc gateway carries AKS cluster traffic | [Preview for AKS on Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/deploy/deployment-azure-arc-gateway-overview?view=azloc-2611); operator proxy until generally available | Tier C after general availability | Open |
| Workload identity on AKS on Azure Local | Preview; enable the OIDC issuer and workload identity at cluster creation ([AKS Arc workload identity](https://learn.microsoft.com/azure/aks-hybrid-edge/local/hyperconverged/workload-identity)); certificate remains the default credential ([ADR-0013](adr/ADR-0013-local-workload-identity.md)) | Tier B tests the preview gateway path; production credential validation remains for general availability | Gateway path passed in Tier B on 10 December 2026; open until general availability |
| Foundry Local, or the optional vLLM fallback, serves the target models on the operator's GPUs | Foundry Local documentation; model register | Tier C | Open |
| The local zone keeps working across Azure Local updates | Azure Local release notes | Tier B per release; Tier C | Open |
| Disconnected and semi-connected operation, HSM integration and ExpressRoute behave as designed | Azure Local, AKS and SQL Server documentation | Tier C | Open |
| Flux verifies the signature of the release source (OCI artifact or Git commit) before it applies a release, through the Flux configuration of Azure Arc or a verified source object that the configuration delivers | [Flux configuration parameters](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/gitops-flux2-parameters) (`ociRepository.verify`, provider `cosign`) | Tier A; Tier B | Refusal of an invalid signature passed in Tier A; Tier B applied only verified releases on 10 December 2026 |
| The Kubernetes version of an AKS cluster on Azure Local is upgraded in place, control plane first and node pools after it, while the site stays connected and its Flux configurations stay compliant | [Supported Kubernetes versions](https://learn.microsoft.com/azure/aks-hybrid-edge/supported-kubernetes-versions); `/azure tier-b-k8s-upgrade` | Tier B; Tier C | Not tested: on 11 December 2026 the command read the Tier B cluster (control plane 1.33.5, node pools `system` and `app` inheriting 1.33.5, provisioning state `Succeeded` for all three) and the platform offered no upgrade for it (`az aksarc get-upgrades` returned an empty list), so no upgrade could start. The command remains in the pipeline for a cluster with an offered version; the upgrade path remains open for Tier C |
| Kubernetes audit events of AKS on Azure Local reach security tooling through the AKS Arc monitoring extension; the `cloud` site uses the audit policy of the K3s API server | [Monitor Kubernetes audit events](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/kubernetes-monitor-audit-events) | Tier B | Passed in Tier B on 14 December 2026 using `Microsoft.AKSArc.AzureMonitor`. Write operations reached the case-sensitive table `ArcK8sAuditAdmin`. `ArcK8sAudit` and `ArcK8sControlPlane` were empty. The diagnostic setting category was `none`; the `AzureDiagnostics` table was absent, not merely empty of matching records. The earlier result did not provide audit evidence. The site diagnostics query the exact table name ([section 9.9](09-security.md#99-administration)) |
| The Azure Policy extension installs on AKS on Azure Local and enforces the approved-registry assignment | [Azure Policy for Arc-enabled Kubernetes](https://learn.microsoft.com/en-us/azure/governance/policy/concepts/policy-for-kubernetes) | Tier B; Tier C | Passed in Tier B on 14 December 2026. Version 1.21.0 was installed without a version pin on the stable release train for cluster Kubernetes 1.33.5, and the Azure Policy and Gatekeeper pods became ready. `/azure tier-b-policy-check` created a temporary assignment of the built-in definition `febd0533-8e55-448f-b837-bd0e06f16469`, limited to `tier-a-tests`, after server-side dry-run admission showed that the probe was admitted without constraint. Gatekeeper then denied the probe through `K8sAzureV2ContainerAllowedImages`, and the assignment was removed. The `azure-local` site stack omits the extension by default; adopters install version 1.21.0 without a pin after the first deployment, while the platform source's admission policies continue to verify image signatures and registries |

## 12.9 Preparing a test subscription

The test environment of the reference implementation lives in one resource group of a dedicated subscription. A subscription owner prepares the subscription once with [`scripts/bootstrap-test-subscription.sh`](../scripts/bootstrap-test-subscription.sh). Everything else is deployed, verified and removed by the Azure operations commands of the pipeline ([command table](../scripts/README.md#azure-operations-command-table)), which sign in with a managed identity that only workflows on the main branch of the repository can use. The [getting started guide](16-getting-started.md) puts the setup, the deployment, the verification and the removal in one order; this section holds the reasons for the requirements and the modes of the setup.

### Requirements

| Requirement | Reason |
| --- | --- |
| The person who runs the setup holds Owner on the subscription, or Contributor together with User Access Administrator or Role Based Access Control Administrator, without conditions | The setup registers resource providers, creates the resource group and the identity, and grants the identity its roles |
| The same person can read the service principals of the directory | The setup stores the object IDs of the Azure Local resource provider and of the Kubernetes runtime application as tags of the resource group, because the pipeline identity cannot read the directory |
| Quota in the region of the test environment (`swedencentral` by default): 20 vCPUs of the Dsv6 family for the build machine and two site nodes (the second for a rebuild beside a running site), 32 vCPUs of the Esv6 family for the Tier B host, 52 regional vCPUs in total, and 10 capacity units of `gpt-5.4-mini` with the `DataZoneStandard` deployment type | The sizes and the model come from the test parameter files; the setup reports the free quota for each and what to request |
| No subscription automation that disables shared key access or public network access of storage accounts | The cloud witness of the nested Azure Local instance needs the storage account key and its public blob endpoint. Automation that stops regular VMs is separate from Tier B and does not stop the Tier B host |
| A GitHub account with administration rights on the repository, signed in to the GitHub CLI | The setup writes the repository variables of the environment; with `--skip-github` it prints them for manual entry instead |

### Running the setup

The setup runs in Azure Cloud Shell (Bash), or in a Linux or WSL shell with the Azure CLI, `jq`, `curl` and Bash 4 or later, from the root of a clone of the repository:

```bash
git clone https://github.com/<owner>/<repository>.git
cd <repository>
az login --tenant <tenant ID>    # not needed in Cloud Shell
az account set --subscription <subscription ID>
gh auth login                    # or pass --skip-github
bash scripts/bootstrap-test-subscription.sh --subscription <subscription ID> --repo <owner>/<repository>
bash scripts/bootstrap-test-subscription.sh --subscription <subscription ID> --repo <owner>/<repository> --check
```

| Mode | Effect |
| --- | --- |
| Setup (no mode option) | Checks the roles of the signed-in account before any change; registers the resource providers and waits up to 15 minutes until all are registered; creates the resource group (`rg-critical-path-test` by default) with its tags, the identity `id-critical-path-github` with federated credentials for the main branch, and its role assignments (Contributor and a constrained Role Based Access Control Administrator on the group, Reader on the subscription); sets the repository variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_RESOURCE_GROUP` and `AZURE_LOCATION`; ends with the capability and quota table. A second run changes nothing |
| `--check` | Changes nothing. Reports the state of every item that the setup creates, followed by the capability and quota table, and exits with status 1 when an item is missing or a capability is short, and with status 2 when the check cannot run to completion |
| `--skip-github` | Prints the repository variables instead of setting them |
| `--remove`, then `--remove --yes` | Retires an environment after the pipeline has removed its deployments. Without `--yes` it only shows what it would remove; with `--yes` it removes the identity's role assignments and the resource group, and a group that still holds other resources only with `--force`. It then lists the soft-deleted Key Vaults, Azure AI services accounts and API Management services of the region with the command that purges each, without purging. It never changes GitHub |

The setup never requests quota. When the table shows a gap, request the named quota in the Azure portal (the **Quotas** page for vCPU families, the quota page of the Microsoft Foundry portal for the model) and run `--check` again until it exits with status 0. `/azure setup-check` runs the same check from the pipeline with the pipeline identity; there, the tags that hold the object IDs of the two service principals show as present but not verified, because the pipeline identity cannot read the directory.

### Moving the test environment to another subscription

The repository variables point at one subscription at a time. To move the environment:

1. Remove every deployment from the current subscription with the pipeline: `/azure site-down <run>` for each site run, `/azure tier-b-down <run>` for a Tier B run, then `/azure cloud-zone-down` and `/azure platform-down`. Deleted Key Vaults, Azure AI services accounts and API Management services remain soft-deleted until their retention period ends; `/azure soft-deleted` lists them, and the owner can purge them with the listed commands.
2. Optionally retire the setup of the current subscription with `--remove --yes`, which needs no `--force` when the resource group holds no other resources. The platform stack removes the Failure Anomalies rule of Application Insights, and `/azure platform-down` deletes the `Application Insights Smart Detection` action group that Azure creates for a new component, unless another alert rule in the subscription refers to it or its references cannot be verified.
3. Run the setup for the new subscription; it repoints the repository variables and keeps the webhook secrets of the repository.
4. Deploy and verify the environment in the new subscription in the order of the [test session](../infra/README.md#test-session). The setup script is not proven in a new tenant: in the reference move, the first deployment stack with deny settings failed with `DeploymentStackTenantRegistrationFailed` and the first platform deployment met an internal error of a private endpoint. Running `/azure platform-up` again completed the platform after both transient failures.

---

Reviewed and curated with the help of AI.
