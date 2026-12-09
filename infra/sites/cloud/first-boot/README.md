# First boot

The cloud site adapter renders a deterministic cloud-init document from the site
settings. It contains neither passwords nor keys. Cloud-init writes the
settings, K3s configuration and scripts with root ownership, then runs the
bootstrap once. It installs the metadata firewall before starting K3s, installs
the pinned tools, raises the node's inotify limits (`fs.inotify.max_user_instances`
8192 and `fs.inotify.max_user_watches` 524288, persisted in
`/etc/sysctl.d/90-critical-path-inotify.conf`; with the distribution's default of
128 instances, Fluent Bit of the Container insights agent fails with "Too many
open files" and sends no container logs), retrieves the scoped registry
password, starts K3s and
Calico, connects the cluster to Arc and configures the OIDC issuer when
workload identity is selected. It creates the Secrets and reports whether the
Service Bus and registry names resolve inside the private endpoint range.

The adapter replaces the seven K3s markers in the rendered settings for each
node. They specify its role, the server's private address and subnet, the expected
number of nodes, its comma-separated labels and taints, and the join secret
name. For every site, provision `site-<run>-join` in Key Vault before
booting the nodes and enable access to that secret. The token is read from
Key Vault into a protected file and the K3s configuration, never passed in
command arguments or written to the console. Agents install and start K3s
with the same metadata firewall
but do not configure Calico, Arc or cluster Secrets. The server waits for the
expected number of Ready nodes before connecting Arc.

After `wait-server`, an agent with the pool label `critical-path/gpu=true`
installs the pinned NVIDIA R580 server driver and container toolkit before
starting K3s. The GPU profile uses `Standard_NC24ads_A100_v4`, with an A100.
The repository key is checked by its primary fingerprint before
it is installed. The signed modules for the running Azure kernel must report
the pinned driver version, and `nvidia-smi -L` must find a GPU. The
`gpu-driver` step reports only the GPU count, not device details. The server
and other agents do not run this step.

The node's bootstrap identity reads the registry credential, and in certificate
mode the exchange certificate, from the platform Key Vault. The node alone can
reach the instance metadata and Azure host endpoints: firewall rules block
traffic from the pod CIDR to both addresses before K3s starts. Scratch files
are created in the node's `/run` tmpfs with restrictive permissions and removed
on exit. The registry configuration remains root-readable on the node.

The firewall installs drops in both `filter FORWARD` and `raw PREROUTING`.
Calico Felix can insert accepting chains ahead of the `FORWARD` rules, so the
effective protection is the `PREROUTING` drop, which runs before those
acceptances. The Tier A test job checks that a pod cannot reach the instance
metadata endpoint.

| Secret | Namespace | Source and keys |
| --- | --- | --- |
| `registry-pull` | `flux-system`, the platform namespaces `cert-manager`, `kyverno`, `istio-system` and `istio-ingress`, and all application namespaces | Key Vault registry password and the scoped token name; `.dockerconfigjson` |
| `database` | Six HTTP unit namespaces | Generated unit password and the unit's login `<unit>-login`; `connection-string` |
| `sql-admin` | `local-data` | Generated administrator password for `lean` and `gpu`; the run's `site-<run>-sql` Key Vault secret for `fidelity`; `password`, `connection-string` |
| `unit-logins` | `local-data` | Generated passwords, one key for each of the seven units, including `evaluation-runner` |
| `run-token-signing` | `decision-service` | Generated Ed25519 private key; `private.pem` |
| `run-token-verification` | `tool-gateway` | Public key derived from the signing key; `public.pem` |
| `exchange-certificate` | `boundary-gateway` | Key Vault, certificate mode only; `certificate.pem` |

The fidelity SQL administrator login is `cpadmin`; other profiles retain the
generated `sa` password. The administrator connection string does not select a database: the
provisioning job selects `master` and `critical_path` for its separate
connections. Unit connection strings select `critical_path`.

Existing Secrets are not replaced. The login Secret is created first so that a
retry can recover the same passwords; a missing signing Secret alongside an
existing verification Secret is refused rather than silently creating a
different key pair.

K3s system images are imported from the pinned air-gap archive for the same
release as the server. Calico uses its pinned operator manifest, CRDs and image
digests because the network must exist before the platform registry and its
policies can supply workloads. Platform sources, application images and their
third-party dependencies instead come from the platform registry, using the
site's scoped pull credential.

Each step writes `first-boot: <step> started` and then `ok` or `failed`, with
no command output. GPU detection writes only a count; resolution writes only
`private` or `public`.
The site command reads these lines from the node's serial console on failure.
An Azure-connected run is needed to validate Arc connectivity, image pulls and
private DNS; local fake-command tests do not establish those properties.

---

Reviewed and curated with the help of AI.
