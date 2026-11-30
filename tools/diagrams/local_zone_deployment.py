from dlib import Diagram, P

d = Diagram(1500, 900, title="Local zone on Azure Local",
            desc="One Azure Local instance per data centre: an AKS enabled by Azure Arc workload cluster with system, application and GPU node pools, model serving with Foundry Local and an optional vLLM fallback, SQL Server 2025 on Azure Local VMs with an availability group, the Arc resource bridge, and the operator's PKI, HSM, backup and write-once storage. An optional second data centre holds a warm standby and the secondary replica; a quorum witness in a third location, outside both data centres, arbitrates the availability group. All connections to Azure are outbound.")
d.text(24, 38, "Local zone on Azure Local", size=19, bold=True)
d.text(24, 60, "Active instance with an optional warm standby in a second data centre; releases pulled by GitOps; all connections to Azure outbound", size=12, color=P["muted"])

# DC A
d.zone(24, 84, 980, 640, "Data centre A: Azure Local instance (active)", P["local"], P["local_bg"], sub="Validated machines with GPUs; mirrored storage; management, compute and storage networks separated")
# AKS cluster
d.rect(44, 140, 640, 404, fill="#FFFFFF", stroke=P["local"], sw=1.4, rx=10)
d.text(58, 162, "AKS enabled by Azure Arc: workload cluster", size=12.5, bold=True, color=P["local"])
d.text(58, 179, "network policies; pod security admission; resource quotas", size=10.5, color=P["muted"])
# node pools
pools = [("System node pool", ["Flux GitOps", "Azure Policy", "monitoring agent", "cert-manager", "Gateway API ingress", "Ratify or Kyverno admission", "OTel collector"]),
         ("Application node pool", ["decision-service", "workflow-host", "tool-gateway", "connector-host", "action-executor", "boundary-gateway", "evaluation-runner (low priority)"]),
         ("GPU node pool", ["Foundry Local inference operator", "language model deployments", "embedding model deployment", "OpenAI-compatible endpoints", "service account token authentication"])]
px = 58
for t, items in pools:
    w = 196
    d.rect(px, 194, w, 336, fill=P["local_bg"] if t != "GPU node pool" else P["agent_bg"], stroke=P["local"] if t != "GPU node pool" else P["agent"], sw=1.1, rx=8)
    d.text(px + w / 2, 214, t, size=11.5, bold=True, color=P["local"] if t != "GPU node pool" else P["agent"], anchor="middle")
    iy = 226
    for it in items:
        d.box(px + 10, iy, w - 20, 36, it, None, color=P["local"] if t != "GPU node pool" else P["agent"], title_size=10.2)
        iy += 42
    px += w + 10

# VMs
d.rect(704, 140, 280, 404, fill="#FFFFFF", stroke=P["data"], sw=1.4, rx=10)
d.text(718, 162, "Azure Local VMs", size=12.5, bold=True, color=P["data"])
d.box(718, 180, 252, 120, "SQL Server 2025", "enabled by Azure Arc; operational store, retrieval index, decision log; availability group primary; TDE keys in the HSM through EKM", color=P["data"], fill=P["data_bg"], title_size=12)
d.box(718, 314, 252, 110, "vLLM GPU VMs (optional fallback)", "GPU passthrough; same model in vLLM format; token check through the cluster", color=P["agent"], fill=P["agent_bg"], title_size=12, dash="5,3")
d.box(718, 438, 252, 92, "Arc resource bridge", "custom location; lifecycle of VMs and AKS clusters requested from Azure", color=P["mgmt"], title_size=12)

# Shared on-prem services in DC A
d.text(44, 572, "Operator services", size=12.5, bold=True, color=P["ink"])
svc = [("PKI and HSM", "certificates; database keys"), ("DNS and proxy", "private link names; egress allowlist"),
       ("Backup server", "native database and VM backups"), ("Write-once storage", "ledger digests"), ("Registry mirror", "images and model packages of the release")]
sx = 44
for t, b in svc:
    d.box(sx, 584, 180, 70, t, b, color=P["ext"], title_size=11.5, body_size=10)
    sx += 188
d.text(44, 690, "Users reach the ingress over the operator network; connectors reach the systems of record; there is no route to control networks.", size=11, color=P["local"], italic=True)

# DC B
d.zone(1024, 84, 452, 500, "Data centre B (optional standby)", P["local"], "#F3F9F6", sub="Same release, kept in sync by GitOps", dash="6,4")
d.box(1044, 150, 412, 92, "AKS workload cluster (warm standby)", "same images and configuration; deployment units at zero replicas until promotion", color=P["local"], title_size=12)
d.box(1044, 258, 412, 92, "SQL Server 2025 secondary replica", "synchronous availability group replica; backups copied between the data centres", color=P["data"], fill=P["data_bg"], title_size=12)
d.box(1044, 366, 412, 92, "Pre-production cluster (optional)", "own identities and namespaces; no action identity; stopped on failover to free capacity", color=P["local"], title_size=12, dash="5,3")
d.box(1044, 474, 412, 92, "Operator services", "own HSM key access, registry mirror and backup; one DNS name for the active ingress, served by the operator DNS of both data centres", color=P["ext"], title_size=12)
d.zone(1024, 604, 452, 120, "Third location", P["ext"], P["ext_bg"], dash="6,4")
d.box(1044, 640, 412, 66, "Quorum witness", "for the availability group across data centres A and B", color=P["ext"], title_size=12)
d.line([(1044, 673), (1014, 673), (1014, 273)], color=P["data"], sw=1.2, dash="4,3", arrow_end=False)
d.line([(984, 240), (1044, 304)], color=P["data"], sw=1.6)
d.label(1010, 262, "AG", size=9.5, color=P["data"], bg=P["white"])

# Outbound to Azure
d.zone(24, 744, 1452, 140, "Outbound connections opened by the local zone", P["cloud"], P["cloud_bg"])
d.box(44, 796, 456, 70, "ExpressRoute private peering", "boundary gateway to the Service Bus private endpoint; registry mirrors pull from the Container Registry private endpoint", color=P["cloud"], title_size=12)
d.box(520, 796, 456, 70, "Arc gateway and operator proxy", "Arc agents and cluster extensions to Azure management endpoints: administration in, telemetry out", color=P["mgmt"], title_size=12)
d.box(996, 796, 460, 70, "Not permitted", "inbound connections from Azure; Kubernetes API access through Azure; run command and script extensions", color=P["warn"], fill=P["warn_bg"], title_size=12)
d.line([(420, 724), (420, 796)], color=P["cloud"], sw=1.8)
d.line([(748, 724), (748, 796)], color=P["mgmt"], sw=1.6, dash="4,3")

d.save("local-zone-deployment")
