# Test site (Tier A)

Bicep and scripts for the cloud-only test site of the local zone, planned for the implementation phase ([test environment](../../docs/12-test-environment.md)):

- an isolated site virtual network without public addresses;
- a security group that denies all inbound traffic, also from the cloud test network;
- egress through a firewall or a NAT gateway;
- K3s virtual machines with the same network policy engine and Gateway API implementation as production, connected to Azure Arc with the production extensions;
- the connection to the platform network by peering or VPN.

A run deploys the site, connects it to Arc, applies the `test-site` overlay through Flux, runs the tests and removes the site.

---

Reviewed and curated with the help of AI.
