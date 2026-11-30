# 12. Test environment

The local zone runs on Azure Local, which requires validated physical hardware in the operator's data centres. Development teams still need a test environment for the local zone that can be created from code, run on demand and used in continuous integration. This document answers whether Azure Local can run in Azure, compares the options, and recommends a tiered test strategy with a cloud-only test site as the default.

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
| Service account tokens, the gateway's certificate credential and secrets | GPU passthrough and GPU node pools; Foundry Local as an extension |
| The OpenAI-compatible model contract, including tool calling and structured output | SQL Server on Azure Local VMs or SQL Managed Instance enabled by Azure Arc |
| SQL features: ledger tables, vector data type, full-text search | Performance, capacity and availability |
| Zone exchange over private endpoints with outbound-only networking | Disconnected operation |
| Behaviour when the link fails, and recovery afterwards | Azure Local updates and their effect on the workload |
| The security boundaries of [section 9.10](09-security.md#910-security-tests-in-the-reference-implementation) | |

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
| 0 Inner loop | Every change on a developer machine | Containers: the [Service Bus emulator](https://learn.microsoft.com/en-us/azure/service-bus-messaging/overview-emulator), a [SQL Server 2025 container](https://mcr.microsoft.com/en-us/artifact/mar/mssql/server/about), a small model on CPU | Application logic, rules, protocol, decision log; not identity or networking (the emulator has no Entra ID or network integration) | None beyond the workstation |
| A Test site (default) | Every pull request or nightly | K3s on Azure VMs in an isolated site network, connected to Azure Arc, with the cloud zone in a test resource group ([section 12.5](#125-tier-a-design)) | The workload contract, identity, GitOps, policy, the model contract, the zone exchange over private endpoints, outbound-only networking, link failures, the security tests | About 0.5 per hour for a lean run (one node, NAT gateway, private endpoints); more for multi-node and firewall runs; Service Bus Premium in the persistent platform group is billed per day (about 22 per messaging unit and day) |
| A+ GPU | Weekly or on a model change | Tier A plus a GPU node (for example a T4 at about 0.53 per hour, or an A100 at about 3.67 per hour in East US), or Arc-connected AKS with Foundry Local for operator validation | The GPU serving path (vLLM, Foundry Local), latency of the target model family | On demand; subject to GPU quota |
| B Nested Azure Local | Monthly, per Azure Local release, before pilot milestones | LocalBox or the virtual deployment | AKS enabled by Azure Arc lifecycle, Azure Local VMs, logical networks, Arc resource bridge, SQL on Azure Local, platform updates | About 29 to 40 per run of eight to ten hours (host VM only) |
| C Validated hardware | Pilot and pre-production | Azure Local on validated machines with GPUs, ExpressRoute private peering | Performance, GPU capacity, availability, recovery, disconnected operation, supportability | Hardware and Azure Local subscription |

Tier A is the environment that the reference implementation will automate. Tier B uses the Jumpstart automation or the Microsoft documentation as they are. Tier C belongs to each adopting organisation.

## 12.5 Tier A design

![Cloud-only test site for the local zone](images/test-environment.svg)

| Resource group | Lifetime | Content |
| --- | --- | --- |
| Platform | Persistent | Service Bus Premium and Key Vault with private endpoints; private DNS zones and the DNS Private Resolver; the Arc gateway; Log Analytics; optionally Azure Firewall with explicit proxy and a VPN gateway pair for network-fidelity runs |
| Cloud zone (test) | Persistent or per run | Container Apps environment, Azure SQL Database with a private endpoint, Azure OpenAI deployments, Content Safety |
| Site | Per run | Site virtual network, network security group, route table, K3s virtual machines without public addresses |

Rules for the test site:

- **Same manifests.** The test site uses the production base manifests with a `test-site` overlay that differs in configuration only.
- **Same extensions and credentials.** Flux, Azure Policy and Azure Monitor are installed on the Arc-connected K3s cluster, and the boundary gateway uses the same certificate credential as in production. Workload identity and the Secret Store extension are generally available for Arc-enabled Kubernetes but not yet usable on AKS enabled by Azure Arc; a separate overlay can enable them to test the future path ([ADR-0013](adr/ADR-0013-local-workload-identity.md)).
- **Same network policy engine and ingress.** K3s is installed without its default ingress controller and network policy implementation; the test site uses the same network policy engine (for example Calico) and the same Gateway API implementation as the production cluster.
- **No hidden Azure identity.** Pods cannot reach the instance metadata endpoint of the virtual machines, so that no component silently uses an Azure managed identity that the local zone would not have.
- **Same data features.** SQL Server 2025 Developer edition in a container image that includes the full-text search package (the standard image does not) provides ledger tables, the vector data type and full-text search. SQL Managed Instance enabled by Azure Arc is not supported on K3s and is validated in Tier B or C.
- **Same model contract.** A small open-weight model runs on CPU with [vLLM](https://docs.vllm.ai/en/latest/getting_started/installation/cpu/) behind the same service name, path, token check and client as production. [Ollama](https://docs.ollama.com/api/openai-compatibility) has no token authentication and suits only the inner loop (Tier 0).

### Pipeline of a Tier A run

1. Deploy the site with Bicep and connect it to the platform network (peering or VPN).
2. Connect the cluster to Azure Arc from inside the site network, through the proxy settings and the Arc gateway.
3. Enable the extensions and point the Flux configuration at the `test-site` overlay.
4. Run the tests: hello-world end to end across both zones, the security tests, the link-failure test and the ledger verification.
5. Remove the Arc connection with the Azure CLI, then delete the site resource group.

## 12.6 Emulating the zone boundary

| Concern | Production | Test site |
| --- | --- | --- |
| Private connectivity | ExpressRoute private peering | VNet peering for continuous integration; a VNet-to-VNet VPN for network-fidelity runs |
| Outbound only | Data-centre firewall | Network security group that denies all inbound traffic, explicitly also from the cloud test network. Peering is bidirectional at the network layer, so the security group, not the peering, enforces the direction |
| Egress | Operator proxy and firewall; for Azure Local optionally the [private path](https://learn.microsoft.com/en-us/azure/azure-local/concepts/private-path-network-overview?view=azloc-2611) with Arc gateway and Azure Firewall explicit proxy | Azure Firewall with [explicit proxy](https://learn.microsoft.com/en-us/azure/firewall/explicit-proxy) for fidelity runs; a NAT gateway for lean runs |
| Arc traffic | Arc gateway and proxy | [Arc gateway for Arc-enabled Kubernetes](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/arc-gateway-simplify-networking) and proxy settings |
| Access to Service Bus and Key Vault | Private endpoints over ExpressRoute | Private endpoints in the platform network; DNS through the resolver |

**Negative tests.** A connection attempt from the cloud test network to the site must fail. Access to the [Service Bus public endpoint](https://learn.microsoft.com/en-us/azure/service-bus-messaging/private-link-service) must be refused at the protocol level, not only at the network level, because disabled public access is enforced by the service.

**Outages.** A pre-created deny rule in the site's security group (a kill switch) simulates the loss of the link. Azure Chaos Studio offers [faults](https://learn.microsoft.com/en-us/azure/chaos-studio/chaos-studio-fault-library) for timed network outages, latency and packet loss. The tests check that the outbox holds messages, that local work continues and that delivery resumes without duplicates.

**Long disconnections** cannot run in continuous integration. They are approximated in Tier A with short time-to-live values and token-expiry tests, observed in a soak test in Tier B, and tested for real only on validated hardware (Tier C). Design for the documented limits: AKS on Azure Local can run [semi-connected for up to 30 days](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/connectivity-modes), and an Arc-enabled Kubernetes cluster must reconnect within the [90-day validity of its certificate](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/faq).

## 12.7 Model serving in test environments

| Purpose | Recommended setup | What it does not verify |
| --- | --- | --- |
| Every continuous integration run | A small instruct model with tool calling on CPU inside the cluster (vLLM or Ollama) | GPU scheduling, real latency, target model quality |
| Quality evaluation with synthetic data | The same client pointed at a hosted open-weight model of the target family in Microsoft Foundry, by configuration only | Local serving behaviour; it crosses the zone boundary, so synthetic data only |
| GPU serving path | A GPU node on demand (Tier A+) with vLLM | Foundry Local as an Azure Local extension |
| Foundry Local operator | Arc-connected AKS in Azure with GPU nodes, as documented for evaluation | AKS on Azure Local specifics |

Use Chat Completions with tool calling as the common interface and keep model-serving manifests in environment overlays, not in the portable base.

## 12.8 Risks and limits

| Risk | Treatment |
| --- | --- |
| Jumpstart is in maintenance mode, and LocalBox depends on hosted images (an image-hosting issue was [open](https://github.com/microsoft/azure_arc/issues/3580) at the time of writing) | Fall back to the documented virtual deployment or MSLab for Tier B |
| No support statement for Arc-enabled Kubernetes on Azure VMs | Use it as a test pattern only; production runs on Azure Local |
| Preview features differ between generic Arc-enabled Kubernetes and AKS enabled by Azure Arc (for example workload identity) | The workload depends only on generally available behaviour; differences stay in overlays |
| GPU quota and capacity | Request quota early; prefer small GPUs or spot capacity for Tier A+ |
| Cost of always-on platform resources (Service Bus Premium is billed per day; Azure Firewall per hour) | Keep one shared platform group; deploy firewall and VPN only for scheduled fidelity runs; budget alerts |
| Tier A cannot reproduce ExpressRoute specifics, Azure Local updates or disconnected operation | Tiers B and C |

---

Reviewed and curated with the help of AI.
