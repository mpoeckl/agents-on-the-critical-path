# Cloud zone infrastructure

Bicep for the cloud zone, planned for the implementation phase ([Azure architecture](../../docs/08-azure-architecture.md#83-cloud-zone)):

- spoke network with subnets for Application Gateway, API Management, the Container Apps environment and private endpoints;
- Container Apps environment with workload profiles and internal ingress;
- Azure SQL Database for the exchange store;
- Service Bus Premium with queues per message type and direction;
- Key Vault and Container Registry;
- Azure OpenAI deployments per model role and Content Safety;
- Application Gateway WAF_v2 and API Management;
- Azure Monitor private link scope;
- managed identities and role assignments per deployment unit.

Hub resources (firewall, ExpressRoute gateway, DNS) come from the organisation's landing zone and are referenced by parameters.

---

Reviewed and curated with the help of AI.
