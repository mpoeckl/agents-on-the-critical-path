# Cloud zone infrastructure

Bicep for the cloud zone, planned for the implementation phase ([Azure architecture](../../docs/08-azure-architecture.md#83-cloud-zone)):

- spoke network with subnets for Application Gateway, API Management, the Container Apps environment, private endpoints and the build runners, with default routes per subnet;
- internal Container Apps environment with workload profiles; ingress per app as in the guidance;
- private DNS zone of the Container Apps environment's default domain;
- Azure SQL Database for the exchange store and Blob Storage for the message archive;
- Service Bus Premium with queues per message type and direction;
- Key Vault and Container Registry (Premium);
- Azure OpenAI deployments per model role and Content Safety;
- Application Gateway WAF_v2 and API Management;
- Azure Monitor private link scope, the OpenTelemetry collector as a container app, and logging options that keep system logs only;
- managed identities and role assignments per deployment unit.

The first deployment creates the network and private DNS, the registry with its private endpoint and the build runner before the images and apps; the registry is never opened to public access ([delivery model](../../docs/13-deployment-and-operations.md#131-delivery-model)).

Hub resources (firewall, ExpressRoute gateway, DNS) come from the organisation's landing zone and are referenced by parameters.

---

Reviewed and curated with the help of AI.
