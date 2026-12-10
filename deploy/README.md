# Deployment manifests

Kubernetes manifests and GitOps configuration for the local zone
([deployment and operations](../docs/13-deployment-and-operations.md)).

| Folder | Content |
| --- | --- |
| `platform/` | Platform source: namespaces, service accounts, roles, network policies (deny by default), resource quotas and certificate issuers |
| `base/` | Kustomize base of the deployment units, applied by namespace-scoped Flux configurations, one per deployment unit |
| `overlays/cloud/` | Cloud site for Tier A and for development: CPU model endpoint, sample connector |
| `overlays/pre-production/` | Azure Local pre-production: no action identity; replays run without action tools |
| `overlays/production/` | Azure Local production: Foundry Local and SQL Server on Azure Local VMs |
| `flux/` | Flux sources and kustomizations that the local cluster pulls |

The shared `base/` is common to every environment; the cloud and Azure Local
platform sources add their site-specific namespaces, policies and infrastructure.
Site values (storage and ingress classes, SQL Server and model endpoints,
`registry`, proxy) come from the site contract through Flux post-build
substitution ([site adapters](../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone)).

## Platform source

The cluster-scoped platform source lives in `platform/`. Its
`infrastructure/` root installs cert-manager and its custom resource
definitions and establishes namespaces, service accounts, roles and quotas.
Apply the matching `policies/` root afterwards; it provides default-deny
network policies, the documented permitted flows and the site's `local-ca`
issuer. The cloud and Azure Local site overlays follow the same order.
The `egress` root follows `policies`, selecting the direct or proxy source
according to the site contract. See
[`platform/README.md`](platform/README.md) for the namespace, identity, network
and certificate contract.

## Units and the cloud overlay

The six HTTP units have a namespace-scoped Deployment, Service and
cert-manager Certificate in `base/<unit>/`. The platform source supplies their
namespaces, service accounts, policies and quotas. The `evaluation-runner` base
contains configuration only; on the test site, the Tier A test image runs the
evaluation runner. Each cloud overlay, including `tier-a-tests`, names its
images by repository name, sets the repository to `${SITE_REGISTRY}/<name>`
and the environment to `tier-a`. The release build pins the digest of every
image in `scripts/build/images.txt` with `kustomize edit set image`, which
matches images by name only, and renders a directory per namespace for
namespace-scoped Flux. A test renders every cloud overlay with these pins and
refuses any container image without a digest, which admission would refuse.

Flux substitutes the site contract's registry, application and system node
label keys and values, storage class, exchange namespace, identity mode,
gateway tenant and client IDs, HTTPS proxy and proxy bypass list. The
`SITE_SQL_ENDPOINT` is used by the site when it supplies the connection
strings, not expanded into these manifests.

## Storage claim binding

A claim used only by a scheduled job stays pending on storage classes that
bind on first use, leaving a release whose objects Flux waits for non-compliant
until the first schedule. A release therefore gives every claim a consumer at
deployment. For the ledger digest claim, the `ledger-digests-binding` Job
mounts the claim and checks its directory.

## Unit configuration

The site supplies `registry-pull` and a `database` Secret in each HTTP unit
namespace, and `registry-pull` in `local-data` and the evaluation namespace.
The `database` key `connection-string` holds the entire connection
string, including the site's SQL Server endpoint (`Server`), the `critical_path`
database (`Database`), the unit's login (`<unit>-login`) and password, `Encrypt=yes` and
`TrustServerCertificate=no`. It is read directly through `secretKeyRef`, not
assembled in a manifest. The provisioning job reads the whole administrator
connection string from `sql-admin/connection-string`; SQL Server reads the SA
password from `sql-admin/password`. The site also supplies `unit-logins` in
`local-data`, with one key named for each of the seven units, and
`run-token-signing/private.pem` in `decision-service` and
`run-token-verification/public.pem` in `tool-gateway`. Certificate identity
mode requires `exchange-certificate/certificate.pem` in `boundary-gateway`.
The site adapter creates these Secrets; no Secret values are in this source.

The cloud `local-data` overlay provides SQL Server with a 16 GiB claim, a
service and a certificate, and a provisioning job using the
`decision-service` image. The job creates the database, the logins of the
seven units and of the ledger verifier, and applies the forward-only
migrations. Each login carries its unit's name with the suffix `-login`,
because the database role of the unit already holds the unit's name and a
database user cannot share its name with a role. The force annotation permits
Flux to replace the completed job when its immutable pod template changes; an
unchanged job is not guaranteed to run again. The release build must arrange
for a template change when provisioning needs to run again. The SQL
configuration forces TLS 1.2 and encryption. SQL Server certificate renewal
may require a SQL pod restart. The SQL Server container drops every capability
except `NET_BIND_SERVICE`: the `sqlservr` binary carries that file capability
and cannot start without it
([mssql-docker issue 769](https://github.com/microsoft/mssql-docker/issues/769));
the restricted Pod Security Standard permits exactly this addition.
The cloud `local-data-external` overlay contains only the provisioning job and
its configuration, without the SQL Server container. Fidelity selects it for
the external SQL Server.

Each HTTP service uses a certificate from `local-ca`, serves HTTPS on port 8443
and reloads its serving certificate and key after renewal. Its init container
combines the system CA bundle with the issuer CA, and the main container sets
`SSL_CERT_FILE` to that bundle for the database driver. The documented driver
behaviour for `Encrypt=yes` and
`TrustServerCertificate=no` requires a trusted CA and hostname verification
([driver documentation](https://learn.microsoft.com/en-us/sql/connect/python/mssql-python/encryption-certificates?view=sql-server-ver17)).
Whether the driver's active native path uses `SSL_CERT_FILE` must be verified
in Tier A; this is an implementation expectation, not a documented guarantee.
The combined bundle is created at pod start, so an issuer CA rotation also
requires restarting the pods. Internal clients use the issuer CA from their
own certificate Secret. Readiness depends on the site-provided Secrets,
certificates, database and released configuration.

The pods disable automatic service account token mounts. Callers project
one-hour tokens with their destination's audience; receiving services project
an API server token and cluster CA for TokenReview and map only the documented
callers, including the Tier A test identity. The boundary gateway projects an
Azure token for workload identity and mounts the optional certificate for
certificate mode. The telemetry collector projects its own Azure token.
Only the boundary gateway receives the site exchange namespace and identity
mode. The boundary gateway and telemetry collector each receive the tenant ID,
their own client ID and the proxy settings.

Release configuration is generated from the existing `base/config/` components
as content-hashed ConfigMaps, with Flux substitution disabled. Units mount
their required files read-only, including nested prompt and model profile
directories. The image retains telemetry configuration. Each HTTP service
exports only to the local `telemetry-collector` using the standard
`OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_CERTIFICATE` settings
documented in the
[OpenTelemetry SDK OTLP exporter configuration](https://opentelemetry.io/docs/languages/sdk-configuration/otlp-exporter/).
The certificate path is `/var/run/tls/ca.crt`, mounted from the service's
cert-manager Secret. The collector applies the generated field allowlist,
buffers exports on a persistent volume and authenticates to Azure Monitor with
its projected workload identity token. Its metrics pipeline converts cumulative
sums and histograms to deltas with the `cumulativetodelta` processor in its
default mode: the first point of a series is exported only when its start time
is set, lies after the collector started and differs from the point's own time;
otherwise that point only sets the baseline for the next delta. A probe that
sends a single cumulative point therefore gives it a start time before its time.
The evaluation runner, local data provisioning jobs and Tier A test workloads
use batch or test entrypoints and do not initialise the HTTP service telemetry
layer, so they do not export signals and receive no collector network access. A site in certificate
identity mode does not deploy the collector; unit export attempts fail and
are dropped. User token configuration, ledger verification and audit export
settings are not configured in these overlays.

| Unit | Configuration folders |
| --- | --- |
| `decision-service` | `agents` and `agents/prompts`, `decision-types`, `exchange`, `release-contracts`, `rule-sets`, `tools`, `workflows` |
| `workflow-host` | `agents` and `agents/prompts`, `decision-types`, `exchange`, `models` and `models/profiles`, `rule-sets`, `tools`, `workflows` |
| `tool-gateway` | `agents` and `agents/prompts`, `decision-types`, `models` and `models/profiles`, `rule-sets`, `tools`, `workflows` |
| `connector-host` | None |
| `action-executor` | `decision-types` |
| `boundary-gateway` | `exchange`, `release-contracts` |
| `evaluation-runner` | `agents` and `agents/prompts`, `decision-types`, `exchange`, `models` and `models/profiles`, `rule-sets`, `tools`, `workflows` |
| `telemetry-collector` | Generated telemetry allowlist and local exporter configuration |

The model-serving overlay supplies the local Tier A vLLM endpoints. The
model-fetch job uses the site's HTTP and HTTPS proxy and bypass list; empty
proxy values leave downloads direct.
`workflow-host` and `tool-gateway` base deployments both obtain
`MODEL_ENDPOINT_REASONING` and `MODEL_ENDPOINT_EMBEDDING` from the site's
`modelEndpoints` contract, because each unit loads every role of its
environment's role file and a missing endpoint setting makes the unit's
configuration invalid. An endpoint address grants no access by itself; the
`model-caller` role in `model-serving` decides which units may call the models.
Both units trust model TLS with
`/var/run/trust/ca-bundle.pem`. In the cloud overlay, both units select
`MODEL_ENVIRONMENT=tier-a`; the cloud workflow host obtains its Azure OpenAI
endpoint and managed identity client ID from the cloud-zone deployment. The
local endpoints authenticate with the projected model token, whose common
audience is `foundry-local`. The cloud proxy accepts only that audience, so the
same client token contract works with Foundry Local. Use
`python -m critical_path.models.smoke --zone local` or `--zone cloud` to check
all configured roles without logging prompts, responses or tokens. Kustomize
builds of these bases require `--load-restrictor LoadRestrictionsNone` for the
shared configuration files.

## Model serving on the cloud site

The cloud `model-serving` overlay runs one CPU vLLM server for each of the
`reasoning` and `embedding` roles. The servers bind only to `127.0.0.1:8000`;
the Services expose the sidecars on port 8443. Each kube-rbac-proxy requires a
projected token with audience `foundry-local`, checks it through TokenReview,
and authorises `services/proxy` with SubjectAccessReview. Its service-specific
resource attributes make Kubernetes RBAC enforce the `model-caller` Role.
The proxy serves TLS certificates issued by `local-ca` and polls the mounted
certificate files every minute with `--tls-reload-interval=1m`.

The `model-fetch` job retrieves the revision-pinned model files from
Hugging Face into the 8 GiB `model-weights` claim. Its egress is limited to
TCP 443 on public addresses outside private, shared, link-local and Azure
platform ranges. The standard-library fetch script honours `HTTPS_PROXY` when
provided. It verifies each pinned weight SHA-256, records the manifest-entry
hash, and logs only a content-free status per file: its progress every 256 MiB
and, for a failure, the error class or HTTP status, written at once so that a
running job shows them. A connection that stalls for 60 seconds fails, so that
the job retries instead of waiting for its deadline. It writes a full-manifest
completion marker only after every file is fetched. Before starting, each
server's init container checks that marker, its manifest-entry hash and pinned
weight hashes. The vLLM containers run offline after the fetch job completes.

The `model-serving-gpu` overlay replaces only the reasoning server with the
digest-pinned CUDA image and schedules it on the GPU pool with runtime
`nvidia` and one `nvidia.com/gpu`. The cloud adapter selects its release path
for profile `gpu`; other sites use the default `model-serving` path. The
embedding server, original fetch job and proxies are unchanged.

The cloud site's `local-path` storage is node-local. The GPU overlay therefore
adds a second model claim and a copy of the fetch job on the GPU node, using
the same manifest, hashes and network policy label. The reasoning server reads
that claim; embedding retains the original claim. This downloads the model
files twice and is necessary because the GPU node cannot mount the CPU node's
local volume.

The served names are `qwen2.5-1.5b-instruct` and `all-minilm-l6-v2`; the
embedding model has 384 dimensions. The reasoning server requests 3 CPUs and
12 GiB of memory, with limits of 4 CPUs and 12 GiB. It uses
`VLLM_CPU_KVCACHE_SPACE=1` (GiB, enough for one request of 8192 tokens in
float32) and, because the container sees every CPU of
the node but may use only its limit, `VLLM_CPU_OMP_THREADS_BIND=nobind` with
`OMP_NUM_THREADS=3`: three inference threads and one CPU left for the serving
framework, instead of one bound thread per CPU of the node competing for the
limit. The reasoning server's arguments, `--enforce-eager --dtype float32`,
run it without torch.compile and in float32. On the nested Azure Local test
site its worker process ended at the first forward pass in bfloat16, in the
start-up profile with compilation and at the first request in eager mode, and a
restart could not load the compile cache of the earlier attempt. Float32 avoids
the bfloat16 and AMX code paths, whose support differs between processors and
virtual machines; the weights then take about 7.75 GiB, which the 12 GiB limit
holds with the cache and the server processes. A
model for tests needs neither compiled kernels nor bfloat16; the GPU variant
clears the arguments and keeps compilation, CUDA graphs and the model's own
data type. The embedding server requests 0.5 CPU and 2 GiB and is limited to 1 CPU
and 3 GiB, with `VLLM_CPU_KVCACHE_SPACE=1` and one thread. These settings
follow the [vLLM CPU documentation](https://docs.vllm.ai/en/latest/getting_started/installation/cpu.html).
Request logging is off by default in the pinned release, which no longer
accepts `--disable-log-requests`. The servers' probes run a short Python
request with a timeout of 10 seconds, so that a busy server is not restarted. Each proxy requests 50m CPU and 64 MiB, with a 128 MiB memory limit.
The fetch job requests 100m CPU and 256 MiB, with a 1 GiB memory limit.

Fetching about 3.2 GB of model files precedes loading both models. Startup can
take up to 15 minutes after the fetch job completes. These endpoints use
`local-ca`, which the model clients trust; `config/models/local-tier-a.yaml`
configures the model roles of the test site.

## Azure Local environments

The `pre-production` and `production` overlays are built and validated here.
Their deployment follows in Tier B and requires an Azure Local site. Both
reuse the unit bases and the cloud provisioning spec and job. They do not
deploy SQL Server or model-serving workloads: SQL Server 2025 runs on an Azure
Local VM, and platform operations install Foundry Local as an Arc extension.
Production HTTP units have two replicas, host-level topology spreading and a
PodDisruptionBudget with one available pod. Pre-production uses one replica.
Its `action-executor` directory is intentionally empty; Flux applies that
directory, so replays run without action tools and no action identity is used.

The operator supplies the same per-unit `database` connection strings and
`registry-pull` credentials as for other sites. In `local-data`, the
provisioning job reads `sql-admin/connection-string`, `unit-logins` and
`sql-tls/ca.crt`; the latter is the operator-PKI authority certificate that
signed the SQL Server VM certificate. The administrator connection string
targets the VM. The units' `database` connection strings must trust the same
certificate chain, because the units trust system authorities and the
`local-ca` issuer. The operator also supplies the run-token, gateway
certificate and CA Secrets required by the units and platform. SQL Server VM
credentials are not stored in these manifests. The model role files
`config/models/local-pre-production.yaml` and
`config/models/local-production.yaml` configure the model roles of these
environments; `config/README.md` describes how their served model names are
confirmed.

Every model client projects the same token audience, `foundry-local`, token
path and request format. Azure Local's policies allow the seven database
clients and the provisioning job to reach `${SITE_SQL_SERVER_PREFIX}` on TCP
1433, and allow `workflow-host`, `tool-gateway` and `evaluation-runner` to
reach `${SITE_MODEL_SERVING_NAMESPACE}` on TCP 443. These site policies add no
general internet rule. The optional vLLM fallback is out of scope; an adopter
must add a narrowly scoped egress rule for its address range.

## Release check

The cloud release includes a `release-check` namespace with one ConfigMap,
`release-marker`. Its `data.version` is set to the release version during the
build. Like every release overlay, it sets its namespace: the Flux extension
applies a release as the `flux-applier` service account of the namespace, which
has no rights in other namespaces. The build also publishes a copy of the complete release under
`<version>-invalid`, changes only the marker to that value, and signs the copy
with a temporary key that is discarded on the build machine.

`/azure release-signature-check <run>` temporarily points the namespace's Flux
source at that copy. The check confirms the OCI source reports that no
matching signature was found, the workload's applied revision does not change
and the marker retains the deployed release version. A verification key that
the source cannot read fails the check instead of counting as a refusal. It then restores the original
release configuration and waits up to 20 minutes, within its deadline, until
every Flux configuration of the site is compliant again, because sources and
Kustomizations reconcile every ten minutes. When a wait ends without the
expected state, it prints the compliance of each Flux configuration and the
state of the release check source, as names, states and reason codes. This
demonstrates that Flux does not apply a release whose signature is invalid.

## Tier A test job

The `tier-a-tests` namespace contains an on-demand Job, not a deployment-time
release. `/azure site-up <run> <version>` therefore does not run these tests or
fail because of them. Start a test with `/azure tier-a-test <run>` after the
site stack and release have succeeded. The command creates a unique
`SITE_TEST_RUN`, applies the signed release configuration, waits for the Job
and its result logs in the platform workspace, prints a table and removes the
test configuration on success or failure.

The Job checks that the Service Bus, registry and registry data host names
resolve only inside the private endpoint prefix; that the instance metadata
endpoint is blocked; that all six HTTP units are ready over TLS using `local-ca`;
that reasoning and embedding model endpoints accept the projected model
audience and reject missing and wrong-audience tokens; and that Service Bus TLS
connects to a private address. It also runs
`python -m critical_path.models.smoke --zone local` with
`MODEL_ENVIRONMENT=tier-a`.

Each check emits one JSON line with the run ID, check name, `passed` or `failed`
outcome, and a short code or `null`. A final JSON line gives the passed and
failed counts. Lines contain no addresses, host names, tokens or response
bodies. Azure Monitor collects only `tier-a-tests` container logs into the
platform workspace; the command waits for the matching summary before
reporting results.

## Inner loop

`inner-loop/compose.yaml` runs SQL Server 2025, the Service Bus emulator and a
telemetry collector for Tier 0. All bind to localhost; the emulator uses the SQL Server container as
its backend. `servicebus-config.json` configures `l2c-inner-loop-check` for
basic checks, `l2c-partner-request` and `c2l-partner-report` with sessions for
ordered partner messages, and `l2c-notification-request` and
`c2l-candidate-event` without sessions. The four new queues use duplicate
detection, bounded delivery and lock settings, a one-hour time to live, and
dead-lettering for expired messages.

The emulator caps the duplicate-detection window at five minutes and the
default time to live at one hour, so the new queues use those limits. It also
has one namespace and no Microsoft Entra ID, so it cannot verify the per-queue
sender and receiver rights. Those rights are tested on the test site.

Run `bash scripts/inner-loop.sh up` to create the ignored `.env` file and wait
for all services. The collector writes filtered JSON to the ignored
`inner-loop/collector-output/` bind mount, which is writable by its non-root
identity. This local directory must contain only synthetic telemetry.
The generated SQL password is retained there between runs;
keep the file private. `bash scripts/inner-loop.sh down` removes the containers
and volumes, but retains `.env`. The emulator connection string is the static
development-only value from the [emulator guide](https://learn.microsoft.com/en-us/azure/service-bus-messaging/test-locally-with-service-bus-emulator).

---

Reviewed and curated with the help of AI.
