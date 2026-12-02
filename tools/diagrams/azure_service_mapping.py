from dlib import Diagram, P

d = Diagram(1600, 1000, title="Azure service mapping",
            desc="Local zone on Azure Local with AKS enabled by Azure Arc, Foundry Local for model serving with an optional vLLM fallback, and SQL Server 2025. Cloud zone in an Azure region with Application Gateway, API Management, Azure Container Apps, Azure OpenAI in Microsoft Foundry, Content Safety, Azure SQL Database, Service Bus Premium, Key Vault, Blob Storage and Container Registry. Managed services are reached only privately, through private endpoints or, for Container Apps, an internal environment; the Application Gateway listener is the only public endpoint. Microsoft Graph is a Microsoft 365 service outside the region, reached outbound through Azure Firewall. Shared services: Microsoft Entra ID, Azure Arc, Azure Monitor, Defender for Cloud, Microsoft Sentinel and Azure Policy.")
d.text(24, 38, "Azure service mapping", size=19, bold=True)
d.text(24, 60, "Services per zone; the local zone opens every connection to the cloud zone and to the management plane", size=12, color=P["muted"])

# Shared services
d.zone(24, 84, 1276, 92, "Shared Azure services (management plane)", P["mgmt"], P["mgmt_bg"])
sx = 338
for t, b in [("Microsoft Entra ID", "users, partners, workloads"), ("Azure Arc", "hybrid management"), ("Azure Monitor", "metrics, logs, traces"),
             ("Defender for Cloud", "posture, threat protection"), ("Microsoft Sentinel", "SIEM in the Defender portal"), ("Azure Policy", "guardrails, admission")]:
    d.box(sx, 102, 150, 58, t, b, color=P["mgmt"], title_size=11.5, body_size=10)
    sx += 160
d.zone(1316, 84, 260, 92, "Microsoft 365", P["ext"], P["ext_bg"])
d.box(1330, 112, 232, 56, "Microsoft Graph", "partner mailbox; Teams activity feed and e-mail notifications", color=P["ext"], title_size=11.5)

# Local zone
LX, LY, LW, LH = 24, 200, 760, 640
d.zone(LX, LY, LW, LH, "Local zone: Azure Local in the operator's data centres", P["local"], P["local_bg"], sub="All data classes; one or more Azure Local instances on validated hardware")
# AKS cluster
d.rect(44, 256, 720, 260, fill="#FFFFFF", stroke=P["local"], sw=1.4, rx=10)
d.text(58, 278, "AKS enabled by Azure Arc: workload cluster", size=12.5, bold=True, color=P["local"])
d.text(58, 295, "system, application and GPU node pools; namespaces per deployment unit; network policies", size=10.5, color=P["muted"])
units = ["decision-service", "workflow-host", "tool-gateway", "connector-host", "action-executor", "boundary-gateway", "evaluation-runner"]
ux, uy = 58, 308
for i, u in enumerate(units):
    col = i % 4
    row = i // 4
    d.box(58 + col * 174, 308 + row * 50, 164, 40, u, None, color=P["local"], title_size=11)
d.box(580, 358, 168, 40, "OTel collector", None, color=P["mgmt"], title_size=11)
d.text(58, 432, "Platform extensions and components", size=11, bold=True, color=P["local"])
pe = ["Flux GitOps", "Azure Policy", "Container insights", "cert-manager and PKI", "Gateway API ingress", "Signature admission"]
for i, t in enumerate(pe):
    col = i % 3
    row = i // 3
    d.box(58 + col * 232, 442 + row * 34, 222, 28, t, None, color=P["integ"], fill=P["integ_bg"], title_size=10.5)

d.box(44, 532, 352, 100, "Model serving on GPUs", "Foundry Local (inference operator on the GPU node pool); optional fallback: vLLM on Azure Local VMs with GPU passthrough; OpenAI-compatible endpoints", color=P["agent"], fill=P["agent_bg"], title_size=12)
d.box(412, 532, 352, 100, "SQL Server 2025 on Azure Local VMs", "enabled by Azure Arc; operational store, retrieval index and decision log (audit records in ledger tables); availability group", color=P["data"], fill=P["data_bg"], title_size=12)
d.box(44, 648, 232, 84, "Operator PKI and HSM", "certificates; database encryption keys through EKM", color=P["ext"], title_size=11.5)
d.box(288, 648, 232, 84, "Write-once storage and backup", "ledger digests; native database backups", color=P["ext"], title_size=11.5)
d.box(532, 648, 232, 84, "Arc resource bridge", "lifecycle of VMs and AKS clusters from Azure", color=P["mgmt"], title_size=11.5)
d.box(44, 748, 720, 76, "Outbound only", "ExpressRoute private peering to the private endpoints of Service Bus and Container Registry; Arc gateway and operator proxy to Azure management endpoints; no inbound path from Azure", color=P["local"], title_size=12)

# Cloud zone
CX, CY, CW, CH = 816, 200, 760, 640
d.zone(CX, CY, CW, CH, "Cloud zone: Azure region", P["cloud"], P["cloud_bg"], sub="Released data classes; hub and spoke network; private endpoints for the managed services; one public listener")
d.box(836, 256, 720, 84, "Network", "hub: Azure Firewall for egress, ExpressRoute gateway, DNS Private Resolver, private DNS zones. Spoke: subnets for Application Gateway, API Management, the Container Apps environment, build machines and private endpoints; default route of the workload subnets to the firewall; public network access disabled on every service", color=P["cloud"], title_size=12)
d.box(836, 356, 230, 84, "Service Bus Premium", "exchange queues per type and direction; private endpoint", color=P["integ"], fill=P["integ_bg"], title_size=11.5)
d.box(1082, 356, 230, 84, "Container Registry", "Premium; signed images for both zones; private endpoint", color=P["integ"], fill=P["integ_bg"], title_size=11.5)
d.box(1328, 356, 228, 84, "Key Vault and Blob Storage", "keys and certificates; message archive", color=P["data"], fill=P["data_bg"], title_size=11.5)
d.box(836, 456, 230, 84, "Azure OpenAI in Microsoft Foundry", "deployment type that meets the data boundary, for example Data Zone", color=P["agent"], fill=P["agent_bg"], title_size=11.5)
d.box(1082, 456, 230, 84, "Azure AI Content Safety", "Prompt Shields on every partner message before a model reads it", color=P["agent"], fill=P["agent_bg"], title_size=11.5)
d.box(1328, 456, 228, 84, "Azure SQL Database", "exchange store, outbox and inbox; row-level security per partner", color=P["data"], fill=P["data_bg"], title_size=11.5)
d.rect(836, 556, 720, 120, fill="#FFFFFF", stroke=P["cloud"], sw=1.4, rx=10)
d.text(850, 578, "Azure Container Apps: workload profiles, internal environment, zone redundant", size=12, bold=True, color=P["cloud"])
cunits = ["partner-exchange", "workflow-host", "exchange-relay", "notification-service", "tool-gateway", "action-executor"]
for i, u in enumerate(cunits):
    col = i % 4
    row = i // 4
    d.box(850 + col * 175, 590 + row * 42, 165, 34, u, None, color=P["cloud"], title_size=11, dash="5,3" if u == "action-executor" else None)
d.box(1200, 632, 165, 34, "OTel collector", None, color=P["mgmt"], title_size=11)
d.box(836, 692, 352, 84, "Application Gateway WAF_v2", "public listener, WAF policy, mutual TLS for partner systems", color=P["cloud"], title_size=11.5)
d.box(1204, 692, 352, 84, "API Management Standard v2", "private inbound; token and certificate checks; quotas", color=P["cloud"], title_size=11.5)
d.text(1082, 806, "The Application Gateway listener is the only public endpoint of the cloud zone.", size=10.5, color=P["cloud"], italic=True)
d.text(1082, 822, "The cloud zone holds no route or credentials into the local zone.", size=10.5, color=P["warn"], italic=True)

# External: users, SoR, partners
d.zone(24, 860, 760, 120, "Operator network and systems of record", P["ext"], P["ext_bg"], label_dx=176)
d.box(44, 900, 230, 64, "Users and client applications", "HTTPS to the ingress", color=P["people"], title_size=11.5)
d.box(290, 900, 474, 64, "Systems of record", "read, change feeds and read-back; non-binding actions through the executor", color=P["ext"], title_size=11.5)
d.zone(816, 860, 760, 120, "External partners", P["ext"], P["ext_bg"])
d.box(836, 900, 340, 64, "Partner systems and staff", "HTTPS with mutual TLS; portal; e-mail", color=P["ext"], title_size=11.5)
d.box(1196, 900, 360, 64, "No connection to control systems", "operational technology networks are out of reach", color=P["warn"], fill=P["warn_bg"], title_size=11.5)

# connections
d.line([(764, 398), (836, 398)], color=P["local"], sw=2.4)
d.label(800, 390, "ExpressRoute", size=9.5, color=P["local"], bold=True, bg=P["white"])
d.line([(951, 900), (951, 776)], color=P["ext"], sw=1.6)
d.line([(1188, 734), (1204, 734)], color=P["cloud"], sw=1.4)
d.line([(1446, 256), (1446, 168)], color=P["ext"], sw=1.4)
d.label(1446, 192, "HTTPS through Azure Firewall", size=9.5, color=P["ext"], bg=P["white"])
d.line([(159, 900), (159, 840)], color=P["people"], sw=1.4)
d.line([(527, 900), (527, 840)], color=P["integ"], sw=1.4, arrow_start=True)

d.save("azure-service-mapping")
