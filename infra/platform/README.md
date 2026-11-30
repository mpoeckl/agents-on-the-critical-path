# Platform resources for test environments

Persistent resources shared by test runs: Service Bus Premium and Container Registry Premium with private endpoints, the self-hosted build runner, Key Vault for test credentials, private DNS zones and the DNS Private Resolver (its inbound endpoint is the DNS server of the site networks), Log Analytics, and optionally Azure Firewall with explicit proxy and a VPN gateway pair for `fidelity` runs. A deployment stack with deny settings protects the group; runs create and delete only their own queues, peerings and role assignments. Planned for the implementation phase ([test environment](../../docs/12-test-environment.md#125-tier-a-design)).

---

Reviewed and curated with the help of AI.
