from dlib import Diagram, P

d = Diagram(1500, 830, title="Cloud zone network",
            desc="Hub and spoke network in the Azure region. The hub holds Azure Firewall, the ExpressRoute gateway, the DNS Private Resolver and the private DNS zones. The spoke holds subnets for Application Gateway, API Management, the internal Container Apps environment, self-hosted build runners and private endpoints. The local zone reaches only the private endpoints of Service Bus and Container Registry over ExpressRoute.")
d.text(24, 38, "Cloud zone network", size=19, bold=True)
d.text(24, 60, "Hub and spoke; one public listener; private endpoints for the managed services; the local zone reaches only the Service Bus and Container Registry endpoints", size=12, color=P["muted"])

# Operator data centres
d.zone(24, 90, 300, 520, "Operator data centres", P["local"], P["local_bg"], sub="Local zone")
d.box(44, 150, 260, 70, "Boundary gateway", "AMQP over TLS to the Service Bus private endpoint", color=P["local"], title_size=12)
d.box(44, 236, 260, 70, "Registry mirror", "pulls the release and images from the registry private endpoint", color=P["local"], title_size=12)
d.box(44, 322, 260, 70, "Operator DNS", "forwards the Service Bus and registry zones to the resolver's inbound endpoint", color=P["local"], title_size=12)
d.box(44, 408, 260, 70, "Arc agents and proxy", "Arc gateway for Azure Local, operator proxy for AKS clusters; separate path", color=P["mgmt"], title_size=12)
d.box(44, 494, 260, 96, "Data-centre firewall", "allows the Service Bus and registry endpoints, and Entra ID and management endpoints through the proxy; no inbound from Azure", color=P["warn"], fill=P["warn_bg"], title_size=12)

# ExpressRoute
d.box(360, 250, 150, 120, "ExpressRoute circuit", "private peering; a VPN is an alternative", color=P["ext"], title_size=12)
d.line([(304, 185), (330, 185), (330, 300), (360, 300)], color=P["local"], sw=2.0)
d.line([(304, 271), (330, 271)], color=P["local"], sw=2.0, arrow_end=False)
d.line([(304, 357), (340, 357), (340, 330), (360, 330)], color=P["local"], sw=1.4, dash="4,3")

# Hub
d.zone(546, 90, 400, 520, "Hub virtual network", P["cloud"], P["cloud_bg"], sub="Connectivity subscription")
d.box(566, 150, 360, 70, "ExpressRoute gateway", "zone redundant; gateway transit to the spoke", color=P["cloud"], title_size=12)
d.box(566, 236, 360, 70, "Azure Firewall", "egress control with FQDN rules; default route target of the workload subnets", color=P["cloud"], title_size=12)
d.box(566, 322, 360, 70, "DNS Private Resolver", "inbound endpoint for the operator DNS; outbound rules", color=P["cloud"], title_size=12)
d.box(566, 408, 360, 70, "Private DNS zones", "linked to hub and spoke: service bus, database, blob, vault, registry, AI services, monitor, Container Apps default domain", color=P["cloud"], title_size=12)
d.box(566, 494, 360, 96, "DDoS protection and policy", "DDoS Network Protection for the public address; Azure Policy denies public network access", color=P["cloud"], title_size=12)
d.line([(510, 300), (538, 300), (538, 185), (566, 185)], color=P["local"], sw=2.0)

# Spoke
SX = 982
d.zone(SX, 90, 494, 600, "Spoke virtual network", P["cloud"], P["cloud_bg"], sub="Workload subscription; peered with the hub")
subnets = [
    ("Application Gateway subnet", "Application Gateway WAF_v2: the only public listener; WAF policy; mutual TLS for partner systems; default internet route"),
    ("API Management subnet", "outbound integration of API Management to the apps; inbound through its private endpoint"),
    ("Container Apps subnet", "internal environment, no public endpoint; ingress per app; default route to the firewall"),
    ("Private endpoint subnet", "Service Bus, SQL Database, Blob Storage, Key Vault, Container Registry, Azure OpenAI, Content Safety, API Management inbound, Azure Monitor private link scope"),
    ("Build runner subnet", "self-hosted runners of the pipeline; push to the registry through its private endpoint; default route to the firewall"),
]
y = 150
for t, b in subnets:
    d.box(SX + 20, y, 454, 92, t, b, color=P["cloud"], title_size=12.5, body_size=10.5)
    y += 104
d.line([(946, 271), (982, 271)], color=P["cloud"], sw=1.6, arrow_start=True)

# Internet
d.zone(24, 640, 922, 170, "Internet and Microsoft 365", P["ext"], P["ext_bg"])
d.box(44, 700, 280, 90, "Partner systems and staff", "HTTPS to the public listener; mutual TLS for systems", color=P["ext"], title_size=12)
d.box(344, 700, 280, 90, "Microsoft Graph and Entra ID", "mailbox, notifications and tokens through the firewall", color=P["ext"], title_size=12)
d.box(644, 700, 282, 90, "No other inbound path", "no public endpoint on any other service", color=P["warn"], fill=P["warn_bg"], title_size=12)
d.line([(300, 700), (300, 625), (964, 625), (964, 206), (1002, 206)], color=P["ext"], sw=1.6)
d.label(420, 618, "HTTPS 443", size=9.5, color=P["ext"], bg=P["white"])
d.line([(566, 290), (556, 290), (556, 680), (484, 680), (484, 700)], color=P["ext"], sw=1.3, dash="4,3")
d.label(520, 684, "egress", size=9.5, color=P["ext"], bg=P["ext_bg"])

# legend note
d.text(982, 722, "Private endpoints used by the local zone: Service Bus (5671 or 443)", size=11, color=P["local"])
d.text(982, 739, "and Container Registry with its data endpoint (443).", size=11, color=P["local"])
d.text(982, 765, "All other services are reachable only from the spoke.", size=11, color=P["muted"])

d.save("cloud-zone-network")
