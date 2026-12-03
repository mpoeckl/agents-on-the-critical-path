# Release build

`/azure build-release` starts the private build machine when it is deallocated,
installs the tools from `tools.sh`, and runs `build-release.sh` through Azure
Run Command. The machine is deallocated on exit only when the command started
it. The operation workflow serialises Azure operations, so only one release
build runs at a time.

The command builds every entry in `images.txt` once from the requested commit,
scans it with Trivy, writes an SPDX JSON software bill of materials, and signs
the image and its attestation with the release key in Key Vault. It also signs
the mirrored third-party images referenced by the rendered cloud overlays.
The platform source is rendered with the release public key and signed with
the separate platform key. Rendered workload manifests are published with
digest-pinned unit images, the migration provisioning job is annotated with
the release version, and each namespace selected by the cloud site has a
directory in the release artefact.

The version is the first seven characters of the Git commit followed by the
workflow run number, for example `0123abc-42`. The tool summary includes the
Ubuntu package versions of Docker, Git and jq and the pinned versions of Azure
CLI, cosign, Flux, ORAS, Kustomize and Trivy. Tool downloads are checked against
their SHA-256 values before installation. `infra/bom.yaml` records the release
tools used by Tier A.

Fixable critical vulnerabilities stop the build. A temporary exception in
`vulnerability-exceptions.yaml` must identify the CVE, explain its reason and
give an expiry date:

```yaml
exceptions:
  - vulnerability: CVE-0000-0000
    reason: Reviewed mitigation while the upstream fix is unavailable.
    expires: 2099-12-31
```

Expired or malformed exceptions do not suppress a finding. Do not add a sample
exception to the file.

The command publishes `releases/summary:<version>` and prints the compact
summary as its final line. It includes image digest references, third-party
signing, per-image severity counts, tool versions, both artefact tags and
digests, both OCI repositories and their public keys. `cp_release_summary`
reads and validates the summary on the build machine for `/azure site-up`;
`cp_release_images` selects the four cloud-zone images for
`/azure cloud-zone-up`.

The operation has an 85-minute deadline. Allow that full budget for the first
uncached build, which downloads tools and builds all images. Later builds keep
the tools and Docker layers on the machine's disk and should take less time;
the actual duration depends on changed layers and scan database updates. The
build-machine operation cannot be benchmarked by the pull request checks.

---

Reviewed and curated with the help of AI.
