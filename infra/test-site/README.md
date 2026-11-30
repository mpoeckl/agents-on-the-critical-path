# Test site (Tier A)

Bicep and scripts for the cloud-only test site of the local zone: an isolated site virtual network without public addresses, a security group that denies all inbound traffic, egress through a firewall or NAT gateway, K3s virtual machines connected to Azure Arc with the production extensions, and the connection to the platform network by peering or VPN. A run deploys the site, connects it to Arc, applies the `test-site` overlay through Flux, runs the tests and removes the site. Planned for the implementation phase ([test environment](../../docs/12-test-environment.md)).

---

Reviewed and curated with the help of AI.

