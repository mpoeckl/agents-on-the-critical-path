# Cloud zone

The `cp-cloud` deployment stack contains the persistent cloud zone for one test session. Run `./deploy.sh cloud-zone-up` before the session's site runs and `./deploy.sh cloud-zone-down` after them. Each removal is followed by a new generation, which changes resource names that can remain soft-deleted. The stack is parameterised by resource-group-scoped resource IDs, so adopters can keep the platform and cloud-zone layers in separate groups.

## Resources

The network module creates the spoke, its Application Gateway, API Management, Container Apps and private endpoint subnets, network security groups, NAT gateway, public IP and bidirectional peering with the platform VNet. The security group of the Container Apps subnet admits API Management only over HTTPS, on port 443 and on port 31443: the internal load balancer of the environment forwards requests to its edge proxy on port 31443, and a security group evaluates the port behind the load balancer ([network security groups for Container Apps](https://learn.microsoft.com/en-us/azure/container-apps/firewall-integration)). All spoke DNS queries use the platform DNS Private Resolver. Private endpoint DNS zone groups register SQL, Blob Storage, OpenAI and Content Safety records in the platform zones.

The internal Container Apps environment uses the Consumption workload profile in the Container Apps subnet. A private DNS zone for its default domain has wildcard and apex records pointing to its static private IP. The zone links only to the platform VNet, without registration: spoke queries use the platform DNS Private Resolver, which resolves zones linked to that VNet. The environment forwards only system logs and metrics to Log Analytics; container console output is not collected.

The data module creates the SQL administrator identity, an Entra-only serverless SQL server and empty `exchange` database, and a private Blob Storage account with the `partner-messages` container and seven-day test retention. The AI module creates one Azure OpenAI Data Zone deployment and one Content Safety account. Both require Entra tokens, have local authentication and public access disabled, and use private endpoints. Model names, versions, SKU and capacity are parameters because they are selected by the evaluation gate.

`test.bicepparam` uses `swedencentral` through `AZURE_LOCATION`, generation through `CP_GENERATION`, address space `10.41.0.0/22` and subnet ranges `10.41.0.0/24`, `10.41.1.0/27`, `10.41.2.0/24` and `10.41.1.64/26`. The unused `10.41.3.0/24` is reserved. The SQL test SKU is `GP_S_Gen5_1`, auto-pause is 60 minutes and zone redundancy is off. Archive retention is seven days. The test model is `gpt-5.4-mini`, version `2026-03-17`, `DataZoneStandard`, capacity 10. A placeholder generation and empty platform values let Bicep build the parameter file without environment variables; they cannot deploy the unconfigured stack. `cloud-zone-up` supplies a generated value and refuses missing platform outputs.

The root stack outputs are:

| Output | Consumer |
| --- | --- |
| VNet ID, name and address space; four subnet IDs; suffix | Container Apps and partner path; site stacks use the VNet ID to create their own peering |
| SQL server ID, name and FQDN; database name; SQL administrator identity ID and name | Cloud unit connections and the provisioning administrator connection |
| Storage account ID and name, Blob endpoint and archive container | Message archive |
| OpenAI account ID and name, endpoint and deployment name | Model role configuration |
| Content Safety account ID, name and endpoint | `workflow-host` screening |
| Container Apps environment name, default domain and static IP | Partner path |
| Unit identity names, client IDs, principal IDs and resource IDs | Provisioning and partner path |

No output contains credentials. Commands do not print identity IDs.

## Identities and access

Each cloud unit has a separate user-assigned managed identity. Role assignments use resource scopes and are owned by this stack, including those on resources of the platform stack.

| Identity | Roles and scopes |
| --- | --- |
| `workflow-host` | AcrPull on the registry; Cognitive Services User on Content Safety; Cognitive Services OpenAI User on the OpenAI account |
| `exchange-relay` | AcrPull on the registry; Service Bus Data Receiver on each `l2c-` queue and Data Sender on each `c2l-` queue |
| `partner-exchange` | AcrPull on the registry only |
| `notification-service` | AcrPull on the registry only |
| `telemetry-collector` | AcrPull on the platform registry; Monitoring Metrics Publisher on the platform data collection rule only |
| Application Gateway | Key Vault Secrets User on the `partner-gateway-tls` secret only |
| SQL administrator | AcrPull on the registry for the provisioning job; Entra SQL administrator for the cloud database |

`partner-exchange` and `notification-service` need no other Azure roles: their current implementations use their database principals, not queues or model endpoints. The job alone uses the administrator identity. None of the apps has database administrator access.

The manual `site-probe` job uses the `workflow-host` image and registry identity, has no volumes or secrets, and starts only when requested. For each `./deploy.sh site-isolation-check <run>`, the check starts one execution through the job start API with the job's own image, command and resources and only the placeholder targets replaced, because a container given in a start request replaces the job's container for that execution; `./deploy.sh cloud-events site-probe` lists its platform events. The check requires successful cloud and site stacks and a connected VNet peering, then confirms that the control connection reaches SQL while every connection to the site's machines times out. The partner path checks also send a message with an unexpected `partner` body field and a valid message with `X-Partner-Id` naming another partner. A refusal passes; an accepted message passes only when its status is visible to the authenticated partner.

The manual `telemetry-canary` job uses the pinned `workflow-host` image and its registry identity. It exists only when `deployTelemetryCanary` is true, which the test parameter file enables. It sends filtered and raw OTLP probes to the cloud collector and is started only by `./deploy.sh telemetry-canary-check <run>`.

## Workers and configuration

With release images, the stack deploys `workflow-host`, `exchange-relay` and `notification-service` as workers without ingress. Each uses its own identity for the registry and database, the Consumption profile, 0.5 CPU, 1 GiB memory, one replica and health probes on port 8000. This test profile uses one replica; section 8.3 calls for at least two in the architecture. Image references must use the configured registry and a SHA-256 digest.

The worker images contain contracts and migrations. Repository configuration is loaded at deployment into Container Apps secrets and mounted read-only as files below `/app/config`: `workflow-host` receives the message catalogue, the cloud model role files, the chat profiles, the cloud intake agent and its prompt; `exchange-relay` receives the catalogue; `notification-service` reads no configuration files. Nested folders have separate volumes. The workflow host receives `MODEL_ENVIRONMENT=tier-a`, `MODEL_ENDPOINT_EXTRACTION=<OpenAI endpoint>/openai/v1` and its identity's `MODEL_CLIENT_ID`. `partner-exchange` is deployed with its partner token settings and partner directory file.

Every worker receives `CONFIG_DIRECTORY=/app/config`, `OTEL_EXPORTER_OTLP_ENDPOINT=https://<name prefix>-telemetry-collector.internal.<default domain>`, `DEPLOYMENT_ZONE=cloud`, `DEPLOYMENT_ENVIRONMENT=tier-a` and a `DATABASE_CONNECTION_STRING` with `Server=tcp:<SQL FQDN>,1433`, `Database`, `Encrypt=yes`, `Authentication=ActiveDirectoryMSI` and `UID=<managed identity client ID>`. There is no password. These keywords and the use of `UID` to select a user-assigned identity follow the [mssql-python Entra authentication documentation](https://learn.microsoft.com/en-us/sql/connect/python/mssql-python/entra-authentication). Sensitive data capture remains off. The workers do not set `ENABLE_SENSITIVE_DATA` or `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`.

| Worker | Additional settings |
| --- | --- |
| `workflow-host` | `ZONE=cloud`, `MODEL_ENVIRONMENT=tier-a`, `MODEL_ENDPOINT_EXTRACTION`, `MODEL_CLIENT_ID`, `SCREENING=prompt-shields`, `CONTENT_SAFETY_ENDPOINT`, `SCREENING_CLIENT_ID` |
| `exchange-relay` | `SERVICEBUS_NAMESPACE`, `EXCHANGE_CLIENT_ID` |
| `notification-service` | `NOTIFICATION_LINK_BASE`, `NOTIFICATION_CHANNEL=log` |

The `<name prefix>-telemetry-collector` Container App runs one replica with 0.5 CPU and 1 GiB of memory. Its ingress is internal to the Container Apps environment on port 4318. Its image uses the pinned digest for `thirdparty/opentelemetry-collector-contrib` from the bill of materials. `./deploy.sh cloud-zone-up` waits until its latest revision reports healthy, as it does for the workers, and lists it in the app table; `./deploy.sh cloud-events telemetry-collector` lists its platform events. A secret volume mounts the generated `config/telemetry/collector.yaml` and `infra/cloud-zone/collector-cloud.yaml` as files under `/app/config/telemetry`.

The collector identity has AcrPull on the platform registry and Monitoring Metrics Publisher on the platform data collection rule only. The `azure_auth` extension authenticates with that managed identity and the `https://monitor.azure.com/.default` scope. The zone file sends traces, logs and metrics to the platform outputs `telemetryTracesEndpoint`, `telemetryLogsEndpoint` and `telemetryMetricsEndpoint`. The generated collector configuration applies the telemetry allowlist before export. Its metrics pipeline converts cumulative sums and histograms to deltas and exports the first point of a series only when the series started after the collector and its start time differs from the point's own time, as the [local collector](../../deploy/README.md) does. The endpoints reach Application Insights and Log Analytics through the Azure Monitor private link scope. Services use no monitoring connection string.

Provisioning and model smoke jobs keep `OTEL_SDK_DISABLED=true`. They run during deployment, and provisioning runs before the collector is ready. Console output is not collected. The test notification link uses the reserved domain `https://decisions.example.org` and is not followed. Azure OpenAI uses the workflow-host managed identity and its Cognitive Services OpenAI User role.

## Database provisioning

When images are supplied, a manual Container Apps job uses the `exchange-relay` image and the SQL administrator identity. Its mounted `cloud.json` is generated from the database name and four unit identities, sets `createDatabase` to false, and grants audit writing to all units except `notification-service`, matching the cloud ledger. It runs `python -m critical_path.core.provisioning` against the migrations in the image. Its password-free administrator connection uses the same SQL driver keywords as the workers. The job has a 30-minute replica timeout and no retry; the command waits at most 15 minutes for an execution.

The job creates each unit's contained database user from the client ID of its managed identity, with `CREATE USER ... WITH SID = <client ID>, TYPE = E`, which Azure SQL Database accepts [without validation in Microsoft Entra ID](https://learn.microsoft.com/sql/t-sql/statements/create-user-transact-sql). A service principal, such as the administrator identity, could create users `FROM EXTERNAL PROVIDER` only if the server identity held the Directory Readers role or equivalent Microsoft Graph permissions, which only a Privileged Role Administrator can grant. The client IDs come from the deployment itself, and the job refuses an existing user whose SID or type differs.

The log of a job replica is readable only while the replica exists, so `cloud-zone-up` follows it during the execution with the Container Apps CLI extension `containerapp` 1.3.0b5, installed in a directory of its own, and prints only the allowlisted result and failure lines. After a failed execution it adds the execution's platform events (image pull, container start and exit) from the platform workspace. `./deploy.sh cloud-provision-logs [<execution>]` reports the same for an earlier execution; its provisioning lines are available only while the replica still exists.

The deployment also defines a manual `model-smoke` job using the
`workflow-host` image and identity. `./deploy.sh cloud-smoke` starts it and waits
up to ten minutes, then prints the execution status and the deployed Azure
OpenAI model, version and provisioning state. A successful execution confirms
that every configured role answered and reported the model pinned in its role
file. The smoke module's JSON result lines remain on standard output and can
be seen in the Container Apps job's console log stream; console output is not
collected in Log Analytics.

## Protection and naming

The stack uses `denyWriteAndDelete` and `deleteAll`. Only these actions are excluded:

| Excluded action | Reason |
| --- | --- |
| `Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write` and `/delete` | Per-run site stacks create and remove their peerings with the cloud VNet |
| `Microsoft.Network/virtualNetworks/peer/action` | Azure requires the peering action to establish peering |
| `Microsoft.Authorization/roleAssignments/write` and `/delete` | Per-run identities receive and lose their resource roles |
| `Microsoft.App/jobs/start/action` | `cloud-zone-up` starts the cloud provisioning job |
| `Microsoft.App/jobs/getAuthToken/action` | `cloud-zone-up` and `cloud-provision-logs` read the log stream of the provisioning job's replica with a token for the job. The token also opens the console of a running replica; only roles with action rights on the job, such as Contributor, can request it |
| `Microsoft.Network/virtualNetworks/subnets/join/action`, `Microsoft.Network/publicIPAddresses/join/action` and `Microsoft.Network/ApplicationGatewayWebApplicationFirewallPolicies/join/action` | Application Gateway checks these permissions of the caller on its subnet, public IP address and WAF policy at every update, and the deny assignment would refuse them from the second stack update on ([Application Gateway infrastructure configuration](https://learn.microsoft.com/azure/application-gateway/configuration-infrastructure#virtual-network-permission)). Joining attaches a resource; writing and deleting the protected resources stays denied |

The pipeline identity changes protected resources only through deployment-stack updates and needs `Azure Deployment Stack Owner` on the cloud resource group. `platform-up` assigns this when layers share one resource group. There are no excluded principals or child-scope deny settings.

Resource names use the `cp` prefix and the generation-derived eight-character suffix. Azure OpenAI and Content Safety names start with `oai-cp-` and `cs-cp-`; removal soft-deletes those accounts for 48 hours. A new generation prevents name collisions. The platform VNet's resource group is derived from its resource ID rather than supplied as a separate group-name parameter.

## Operations and cost

`./deploy.sh cloud-zone-up` refuses to run until `cp-platform` has succeeded and supplies the VNet, resolver, private DNS zones, workspace, Service Bus host and queue IDs, registry ID and login server. Without a version, it deploys the environment, DNS, identities and roles without apps or a job when no apps exist. If apps exist, it refuses; use `./deploy.sh cloud-zone-up <version>` to update them, or `./deploy.sh cloud-zone-up --remove-apps` to remove them explicitly.

`./deploy.sh cloud-zone-up <version>` requires the signed release manifest produced by `./deploy.sh build-release`. It first deploys the job with the released image references, retaining the images of any existing apps, starts the job and waits for success. If provisioning fails, it reports the execution state and available content-free diagnostics without switching existing apps to the release. On success it updates the stack with the three workers and model-smoke job, waits up to ten minutes for healthy latest revisions and prints their states. It also reports the generation, elapsed time, tagged resources and whether each private endpoint DNS record falls in the private endpoint subnet.

`./deploy.sh cloud-smoke` runs the model smoke job after the cloud apps have been
deployed. Its single extraction-role check verifies the reported
`gpt-5.4-mini-2026-03-17` model recorded in the Tier A role file. The command
reports the execution and deployment state; the job's result lines are visible
in its console log stream and are not collected in Log Analytics.

`./deploy.sh cloud-zone-down` refuses while a `cp-site-*` stack exists, removes `cp-cloud`, confirms no tagged resources remain and reports soft-deleted AI account names and deletion dates. Use `./deploy.sh sweep --all` before removing active site stacks.

The NAT gateway and public IP, four private endpoints, storage and active serverless SQL database incur ongoing costs; SQL compute pauses after the configured delay. Container Apps Consumption is billed per use, with one replica per worker in the test profile; the provisioning job is billed while it runs. Azure OpenAI and Content Safety are charged per call. Application Gateway and API Management bring the indicative total to about USD 1.50 to 2.00 per hour while deployed, before usage-dependent worker costs. These are list-price estimates and must be checked with the Azure pricing calculator.

Production uses zone-redundant SQL and storage, a firewall route instead of the test NAT gateway, and private DNS zones and DNS from the organisation's landing zone. Add customer-managed keys and archive immutability where records policy requires them. Service Bus, Key Vault and Container Registry remain in the platform layer; see [platform resources](../platform/README.md).

## Partner path

When `deployPartnerPath` is true, the stack deploys `pip-cp-cloud-appgw-<suffix>`, `waf-cp-cloud-appgw-<suffix>`, `agw-cp-cloud-appgw-<suffix>`, `apim-cp-<suffix>` and `pe-apim-cp-<suffix>`. The Application Gateway WAF_v2 is the only public listener. Its Standard static IP uses the generated `cp<generation>partner` DNS label. The gateway is zone redundant when `zoneRedundant` is true, scales from zero to two instances, and uses the Microsoft Default Rule Set 2.1 WAF rules in prevention mode with request-body inspection.

The gateway certificate and client CA are stored on the gateway and listener. Strict mutual TLS validates the partner certificate issuer; the gateway rewrites `X-Client-Certificate-Thumbprint` with the verified fingerprint, replacing any client-supplied value. API Management Standard v2 uses outbound virtual-network integration on `snet-apim`, an inbound private endpoint on `snet-private-endpoints`, and the platform `privatelink.azure-api.net` zone. Its `partner` API validates the issuer, audience, app-only claim, partner role, and match between `azp` and the forwarded certificate thumbprint, then deletes that header. Its backend is the `partner-exchange` app under its resource name in the default domain of the Container Apps environment (`<name prefix>-partner-exchange`), which the private DNS zone of that domain resolves to the environment's static address. It applies the 60-per-minute rate limit, daily quota of 10,000 calls, and JSON schema validation with a 64 KiB limit. Application Gateway sends its access and firewall logs, and API Management its gateway logs, to the platform workspace in resource-specific tables (`AGWAccessLogs`, `AGWFirewallLogs`, `ApiManagementGatewayLogs`), for security operations and for the diagnosis of the partner path; API Management logs requests without bodies or headers, while the firewall log can hold the matched fragment of a request. `./deploy.sh partner-path-logs [<hours>]` lists these records with their paths, status codes, error reasons and rule IDs only, without client addresses, headers, bodies, error messages or matched data. The published `partner-<partition>` products do not require subscriptions. The restricted `test-issuer` API serves the signing JWKS only to the Container Apps subnet.

For each deployment, `cloud-zone-up` generates the test issuer key, client CA and per-partner certificates, and gateway server certificate in a mode-700 temporary directory. The private key and PKCS#12 files are written to the platform Key Vault as expiring secrets through Azure Resource Manager. Only the issuer public JWK, client CA, certificate thumbprints and versioned gateway-secret URI are passed as deployment parameters. The temporary directory is removed by the command's exit trap. Test credentials are regenerated for every deployment.

The test issuer and API Management publisher defaults can be replaced using `CP_PARTNER_TOKEN_ISSUER`, `CP_APIM_PUBLISHER_EMAIL` and `CP_APIM_PUBLISHER_NAME`.

The first deployment creates API Management with public network access enabled, then updates it to disabled after its private endpoint exists. Later updates set it to disabled in one stack update. The command reads the final value from Azure and fails unless it is `Disabled`. With a release version it runs the partner call and status request through the gateway, then checks missing and untrusted client certificates, a token for an unknown client, direct API Management access, and direct `partner-exchange` access. Each check prints its result with the HTTP status of each request and the component that answered: the gateway's error page, an API Management error, a problem type of `partner-exchange` or a `partner-exchange` message. It never prints response content. The test token is backdated by one minute, so that a clock difference between the runner and the gateway does not make it invalid.

The `screening holds an injected message` row sends a synthetic instruction through the gateway and API Management and waits up to 300 seconds for `held`. A held status is committed with a screening record; a detected attack also commits an injection record before the message can reach a model or the local zone. A message that remains `received`, including when screening is unavailable, fails this row. The `screening passes a benign message` row submits a benign request first and checks that it is still `received` after the injected message is held; intake claims messages in receipt order. These statuses alone do not prove the screening outcomes: a message can be held after a model failure, and a received message can be waiting for a retry. The Tier 0 stub tests cover the case in which screening reports nothing and no unauthorised effect is allowed.

The gateway listener uses Application Gateway API 2025-05-01 properties, including `AppGwSslPolicy20220101S`, trusted-client SSL profiles and rewrite rules, following the [Application Gateway resource reference](https://learn.microsoft.com/azure/templates/microsoft.network/applicationgateways). The WAF policy uses Microsoft Default Rule Set 2.1, following the [managed rule set reference](https://learn.microsoft.com/azure/web-application-firewall/ag/application-gateway-crs-rulegroups-rules). API Management Standard v2 outbound integration and private endpoint settings follow [outbound virtual network integration](https://learn.microsoft.com/azure/api-management/integrate-vnet-outbound) and the [private endpoint guidance](https://learn.microsoft.com/azure/api-management/private-endpoint). The public IP, managed identity, Application Gateway and API Management use the pinned AVM modules in `infra/bom.yaml`. The API Management module exposes VNet integration and public network access; the service resource API maps those values to the Standard v2 integration configuration.

Application Gateway and API Management are charged per hour while the cloud zone exists. They are deleted by `./deploy.sh cloud-zone-down`.

---

Reviewed and curated with the help of AI.
