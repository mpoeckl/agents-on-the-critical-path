# Cloud zone

The `cp-cloud` deployment stack contains the persistent cloud zone for one test session. Run `/azure cloud-zone-up` before the session's site runs and `/azure cloud-zone-down` after them. Each removal is followed by a new generation, which changes resource names that can remain soft-deleted. The stack is parameterised by resource-group-scoped resource IDs, so adopters can keep the platform and cloud-zone layers in separate groups.

## Resources

The network module creates the spoke, its Application Gateway, API Management, Container Apps and private endpoint subnets, network security groups, NAT gateway, public IP and bidirectional peering with the platform VNet. All spoke DNS queries use the platform DNS Private Resolver. Private endpoint DNS zone groups register SQL, Blob Storage, OpenAI and Content Safety records in the platform zones.

The internal Container Apps environment uses the Consumption workload profile in the Container Apps subnet. A private DNS zone for its default domain has wildcard and apex records pointing to its static private IP. The zone is linked to both the spoke and the platform VNet without registration, so the platform resolver can answer queries from the cloud and site networks. The environment forwards only system logs and metrics to Log Analytics; container console output is not collected.

The data module creates the SQL administrator identity, an Entra-only serverless SQL server and empty `exchange` database, and a private Blob Storage account with the `partner-messages` container and seven-day test retention. The AI module creates one Azure OpenAI Data Zone deployment and one Content Safety account. Both require Entra tokens, have local authentication and public access disabled, and use private endpoints. Model names, versions, SKU and capacity are parameters because they are selected by the evaluation gate.

`test.bicepparam` uses `swedencentral` through `AZURE_LOCATION`, generation through `CP_GENERATION`, address space `10.41.0.0/22` and subnet ranges `10.41.0.0/24`, `10.41.1.0/27`, `10.41.2.0/24` and `10.41.1.64/26`. The unused `10.41.3.0/24` is reserved. The SQL test SKU is `GP_S_Gen5_1`, auto-pause is 60 minutes and zone redundancy is off. Archive retention is seven days. The test model is `gpt-5.4-mini`, version `2026-03-17`, `DataZoneStandard`, capacity 10. `cloud-zone-up` reads `CP_PLATFORM_VNET_ID`, `CP_RESOLVER_INBOUND_IP`, `CP_PRIVATE_DNS_ZONE_IDS` and `CP_LOG_ANALYTICS_WORKSPACE_ID` from the platform stack outputs. The generation fallback `g000000` lets Bicep build the parameter file without environment variables; it is a placeholder, and `cloud-zone-up` always supplies a generated value and refuses missing platform outputs, which prevents deploying the unconfigured defaults.

The root stack outputs are:

| Output | Consumer |
| --- | --- |
| VNet ID, name and address space; four subnet IDs; suffix | M6-11 Container Apps and M6-12 partner path; site stacks use the VNet ID to create their own peering |
| SQL server ID, name and FQDN; database name; SQL administrator identity ID and name | M6-11 builds `DATABASE_CONNECTION_STRING` for cloud units and the provisioning administrator connection |
| Storage account ID and name, Blob endpoint and archive container | M6-11 configures the message archive |
| OpenAI account ID and name, endpoint and deployment name | M6-16 model role configuration |
| Content Safety account ID, name and endpoint | M6-11 `CONTENT_SAFETY_ENDPOINT` |

No output contains credentials. The SQL administrator identity has no Azure role; it is the Entra administrator used by the M6-11 provisioning job to create contained database users.

## Protection and naming

The stack uses `denyWriteAndDelete` and `deleteAll`. Only these actions are excluded:

| Excluded action | Reason |
| --- | --- |
| `Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write` and `/delete` | Per-run site stacks create and remove their peerings with the cloud VNet |
| `Microsoft.Network/virtualNetworks/peer/action` | Azure requires the peering action to establish peering |
| `Microsoft.Authorization/roleAssignments/write` and `/delete` | Per-run identities receive and lose their resource roles |
| `Microsoft.App/jobs/start/action` | M6-11 starts the cloud provisioning job |

The pipeline identity changes protected resources only through deployment-stack updates and needs `Azure Deployment Stack Owner` on the cloud resource group. `platform-up` assigns this when layers share one resource group. There are no excluded principals or child-scope deny settings.

Resource names use the `cp` prefix and the generation-derived eight-character suffix. Azure OpenAI and Content Safety names start with `oai-cp-` and `cs-cp-`; removal soft-deletes those accounts for 48 hours. A new generation prevents name collisions. The platform VNet's resource group is derived from its resource ID rather than supplied as a separate group-name parameter.

## Operations and cost

`/azure cloud-zone-up` refuses to run until `cp-platform` has succeeded, reads and validates the platform outputs and DNS zones, then creates or updates `cp-cloud`. It reports the generation, elapsed time, tagged resources and whether each private endpoint DNS record falls in the private endpoint subnet. `/azure cloud-zone-down` refuses while a `cp-site-*` stack exists, removes `cp-cloud`, confirms no tagged resources remain and lists soft-deleted AI account names and deletion dates. Use `/azure sweep --all` before removing active site stacks.

The NAT gateway and public IP, four private endpoints, storage and active serverless SQL database incur ongoing costs; SQL compute pauses after the configured delay. Azure OpenAI and Content Safety are charged per call. Application Gateway and API Management added by M6-12 bring the indicative total to about USD 1.50 to 2.00 per hour while deployed. These are list-price estimates and must be checked with the Azure pricing calculator.

Production uses zone-redundant SQL and storage, a firewall route instead of the test NAT gateway, and private DNS zones and DNS from the organisation's landing zone. Add customer-managed keys and archive immutability where records policy requires them. Service Bus, Key Vault and Container Registry remain in the platform layer; see [platform resources](../platform/README.md).

M6-11 adds managed identities, applications and the provisioning job. M6-12 adds Application Gateway, API Management, the test issuer and partner path.

---

Reviewed and curated with the help of AI.
