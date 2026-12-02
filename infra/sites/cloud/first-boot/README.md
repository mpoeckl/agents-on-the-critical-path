# First boot

The cloud site adapter renders a deterministic cloud-init document from the site
settings. It contains neither passwords nor keys. Cloud-init writes the
settings, K3s configuration and scripts with root ownership, then runs the
bootstrap once. It installs the metadata firewall before starting K3s, installs
the pinned tools, retrieves the scoped registry password, starts K3s and
Calico, connects the cluster to Arc and configures the OIDC issuer when
workload identity is selected. It creates the Secrets and reports whether the
Service Bus and registry names resolve inside the private endpoint range.

The node's bootstrap identity reads the registry credential, and in certificate
mode the exchange certificate, from the platform Key Vault. The node alone can
reach the instance metadata and Azure host endpoints: firewall rules block
traffic from the pod CIDR to both addresses before K3s starts. Scratch files
are created in the node's `/run` tmpfs with restrictive permissions and removed
on exit. The registry configuration remains root-readable on the node.

The firewall installs drops in both `filter FORWARD` and `raw PREROUTING`.
Calico Felix can insert accepting chains ahead of the `FORWARD` rules, so the
effective protection is the `PREROUTING` drop, which runs before those
acceptances. The planned Tier A test job (M6-17) will check that a pod cannot
reach the instance metadata endpoint.

| Secret | Namespace | Source and keys |
| --- | --- | --- |
| `registry-pull` | `flux-system`, `kyverno` and all application namespaces | Key Vault registry password and the scoped token name; `.dockerconfigjson` |
| `database` | Six HTTP unit namespaces | Generated unit password; `connection-string` |
| `sql-admin` | `local-data` | Generated administrator password; `password`, `connection-string` |
| `unit-logins` | `local-data` | Generated passwords, one key for each of the seven units, including `evaluation-runner` |
| `run-token-signing` | `decision-service` | Generated Ed25519 private key; `private.pem` |
| `run-token-verification` | `tool-gateway` | Public key derived from the signing key; `public.pem` |
| `exchange-certificate` | `boundary-gateway` | Key Vault, certificate mode only; `certificate.pem` |

The administrator connection string does not select a database: the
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
no values or command output. Resolution writes only `private` or `public`.
The site command reads these lines from the node's serial console on failure.
An Azure-connected run is needed to validate Arc connectivity, image pulls and
private DNS; local fake-command tests do not establish those properties.

---

Reviewed and curated with the help of AI.
