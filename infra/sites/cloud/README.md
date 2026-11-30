# Site adapter: cloud site

Bicep and scripts that create a local-zone site in Azure for the Tier A test site and for development, and fill the site contract ([site adapters](../../../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone)). Planned for the implementation phase:

- an isolated site virtual network without public addresses;
- a security group that denies inbound traffic from outside the site, also from the platform and cloud test networks, and allows traffic between the site's machines;
- egress through a NAT gateway or, in the `fidelity` profile, Azure Firewall with explicit proxy;
- K3s virtual machines with the same network policy engine and Gateway API implementation as Azure Local, connected to Azure Arc;
- SQL Server 2025 in a container (`lean`) or on an Azure VM (`fidelity`), and a GPU node in the `gpu` profile;
- the connection to the platform network by peering or VPN, and to the cloud test network by peering;
- bootstrap at first boot with an identity created for the run; a cleanup step that always runs, and a scheduled sweep of stale runs;
- the site contract output for the shared cluster configuration in [`local-zone/`](../../local-zone/README.md).

A test run deploys the site, connects it to Arc, applies the shared cluster configuration with the `cloud` overlay, runs the tests and removes the site ([test environment](../../../docs/12-test-environment.md#125-tier-a-design)).

---

Reviewed and curated with the help of AI.
