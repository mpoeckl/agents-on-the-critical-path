from dlib import Diagram, P

d = Diagram(1400, 640, title="Planes between the local zone and Azure",
            desc="Three planes connect the local zone with Azure: application data through the zone exchange, administration through Azure Resource Manager and Azure Arc, and telemetry without content. Software is pulled separately. The local zone opens every connection; administrative commands arrive over connections that the Arc agents open.")
d.text(24, 38, "Planes between the local zone and Azure", size=19, bold=True)
d.text(24, 60, "Kept apart, each with its own controls; every connection is opened from the local zone", size=12, color=P["muted"])

d.zone(24, 90, 470, 520, "Local zone", P["local"], P["local_bg"], sub="Azure Local in the operator's data centres")
d.box(44, 150, 430, 80, "Workloads and data", "AKS workloads, SQL Server, model serving; all content stays here", color=P["local"], title_size=13)
d.box(44, 245, 430, 60, "Boundary gateway", "opens the exchange connection", color=P["integ"], fill=P["integ_bg"], title_size=12)
d.box(44, 320, 430, 80, "Platform", "Azure Local machines, Arc agents and resource bridge, cluster extensions, guest VMs", color=P["local"], title_size=13)
d.box(44, 415, 430, 60, "Collector", "telemetry filtered to identifiers and measures", color=P["mgmt"], title_size=12)
d.box(44, 490, 430, 60, "Release admission", "signed images and verified model packages only", color=P["integ"], fill=P["integ_bg"], title_size=12)

d.zone(900, 90, 476, 520, "Azure", P["cloud"], P["cloud_bg"], sub="Region of the cloud zone and the management plane")
d.box(920, 150, 436, 90, "1  Cloud zone: Service Bus queues", "allow-listed message types with released values", color=P["integ"], fill=P["integ_bg"], title_size=12.5)
d.box(920, 260, 436, 110, "2  Azure Resource Manager and Azure Arc", "lifecycle of VMs and clusters, extensions, GitOps configuration, policy, updates, remote support with consent", color=P["mgmt"], fill="#FFFFFF", title_size=12.5)
d.box(920, 390, 436, 90, "3  Azure Monitor, Defender for Cloud, Microsoft Sentinel", "metrics, health, security alerts, inventory; no content", color=P["mgmt"], fill="#FFFFFF", title_size=12.5)
d.box(920, 500, 436, 90, "Software supply: Container Registry and model packages", "signed images and hash-verified models, pulled", color=P["integ"], fill=P["integ_bg"], title_size=12.5)

d.line([(474, 275), (700, 275), (700, 195), (920, 195)], color=P["local"], sw=2.2, arrow_start=True)
d.label(810, 187, "1 application data, both directions", size=10, color=P["local"], bold=True, bg=P["white"])
d.line([(920, 315), (720, 315), (720, 360), (474, 360)], color=P["mgmt"], sw=1.8, dash="6,3")
d.label(596, 352, "2 commands over agent connections", size=10, color=P["mgmt"], bold=True, bg=P["white"])
d.line([(474, 445), (740, 445), (740, 435), (920, 435)], color=P["mgmt"], sw=1.8, dash="2,3")
d.label(830, 427, "3 telemetry out", size=10, color=P["mgmt"], bold=True, bg=P["white"])
d.line([(920, 545), (760, 545), (760, 520), (474, 520)], color=P["integ"], sw=1.8)
d.label(840, 537, "software pulled", size=10, color=P["integ"], bold=True, bg=P["white"])

d.save("planes")
