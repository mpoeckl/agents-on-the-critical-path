from dlib import Diagram, P

d = Diagram(1500, 860, title="Cloud-only test site for the local zone",
            desc="Tier A test environment in Azure. A site virtual network emulates the operator data centre: K3s on Azure virtual machines without public addresses, connected to Azure Arc with the same extensions as production, a SQL Server 2025 container and a small CPU model behind an OpenAI-compatible endpoint. The network security group denies all inbound traffic, including from the cloud test network. Egress goes through Azure Firewall or a NAT gateway. VNet peering or a VPN stands in for ExpressRoute; Service Bus and Key Vault are reached through private endpoints.")
d.text(24, 38, "Cloud-only test site for the local zone (Tier A)", size=19, bold=True)
d.text(24, 60, "Same images, same Arc extensions, same model interface and the same outbound-only network rules as the local zone; no Azure Local hardware", size=12, color=P["muted"])

# Site VNet (ephemeral)
d.zone(24, 90, 640, 640, "Site virtual network (ephemeral, per run)", P["local"], P["local_bg"], sub="Stands in for the operator data centre; no public addresses")
d.rect(44, 150, 600, 360, fill="#FFFFFF", stroke=P["local"], sw=1.4, rx=10)
d.text(58, 172, "K3s on Azure virtual machines, connected to Azure Arc", size=12.5, bold=True, color=P["local"])
d.text(58, 189, "same base manifests as production; a test-site overlay that differs in configuration only", size=10.5, color=P["muted"])
items = [("Arc agents and extensions", "Flux, Azure Policy, Azure Monitor; gateway certificate credential as in production"),
         ("Deployment units", "decision-service, workflow-host, tool-gateway, connector-host, action-executor, boundary-gateway, evaluation-runner"),
         ("SQL Server 2025 container", "Developer edition with the full-text package: ledger, vector, full-text"),
         ("Model endpoint on CPU", "small open-weight model with vLLM; same path, token check and client"),
         ("Sample system of record", "table-backed sample connector for the hello-world flow"),
         ("Collector", "same telemetry allowlist as production")]
for i, (t, b) in enumerate(items):
    col = i % 2
    row = i // 2
    d.box(58 + col * 292, 202 + row * 100, 280, 88, t, b, color=P["local"], title_size=11.5, body_size=10)
d.box(44, 530, 600, 80, "Network security group", "deny all inbound, explicitly also from the cloud test network; allow traffic inside the subnet; instance metadata endpoint blocked for pods", color=P["warn"], fill=P["warn_bg"], title_size=12)
d.box(44, 626, 600, 84, "Egress", "default route to Azure Firewall with explicit proxy (fidelity runs) or a NAT gateway (lean runs); allowlist of management endpoints; Arc gateway for Arc traffic", color=P["local"], title_size=12)

# Connectivity
d.box(690, 300, 150, 140, "ExpressRoute stand-in", "VNet peering for continuous integration, or a VNet-to-VNet VPN", color=P["ext"], title_size=12)
d.line([(644, 370), (690, 370)], color=P["local"], sw=2.2)
d.label(667, 362, "opens", size=9.5, color=P["local"], bold=True, bg=P["white"])

# Platform (persistent)
d.zone(866, 90, 610, 300, "Platform resource group (persistent)", P["mgmt"], P["mgmt_bg"])
plat = [("Service Bus Premium", "private endpoint; one namespace, queues per run"), ("Key Vault", "private endpoint"),
        ("Private DNS and resolver", "private link zones; inbound endpoint"), ("Arc gateway", "kept, because it takes time to create"),
        ("Azure Firewall (optional)", "explicit proxy for network-fidelity runs"), ("Log Analytics", "telemetry of the test runs")]
for i, (t, b) in enumerate(plat):
    col = i % 2
    row = i // 2
    d.box(886 + col * 290, 140 + row * 78, 280, 66, t, b, color=P["mgmt"], title_size=11.5, body_size=10)
d.line([(840, 370), (866, 370)], color=P["local"], sw=2.2)

# Cloud zone test
d.zone(866, 410, 610, 320, "Cloud zone resource group (test)", P["cloud"], P["cloud_bg"])
cz = [("Container Apps environment", "partner-exchange, workflow-host, tool-gateway, exchange-relay, notification-service"),
      ("Azure SQL Database", "exchange store; private endpoint"),
      ("Azure OpenAI deployments", "cloud model roles; optional open-weight stand-in for quality runs with synthetic data"),
      ("Content Safety", "Prompt Shields for sample partner messages")]
for i, (t, b) in enumerate(cz):
    col = i % 2
    row = i // 2
    d.box(886 + col * 290, 460 + row * 120, 280, 104, t, b, color=P["cloud"], title_size=11.5, body_size=10)

# Tests band
d.zone(24, 750, 1452, 96, "Tests that run against the test site", P["ext"], P["ext_bg"])
tests = ["Hello-world end to end across both zones", "Permission matrix and commit boundary", "Cloud to site connection fails",
         "Service Bus public endpoint refused", "Link down: outbox waits, work continues", "Ledger and chain verification"]
tx = 44
for t in tests:
    d.box(tx, 792, 228, 42, t, None, color=P["ext"], title_size=10.5)
    tx += 238

d.save("test-environment")
