# Release build

`./deploy.sh build-release` starts the private build machine when it is deallocated,
installs the tools from `tools.sh`, and runs `build-release.sh` through Azure
Run Command. The machine is deallocated on exit only when the command started
it. A host-local `flock` lease serialises operations using the build machine, so
only one release build runs at a time.

The command builds every entry in `images.txt` once from the requested commit,
scans it with Trivy, writes an SPDX JSON software bill of materials, and signs
the image and its attestation with the release key in Key Vault. It also signs
the mirrored third-party images referenced by the rendered cloud overlays.
Run `./deploy.sh mirror-images` before `./deploy.sh build-release` so all third-party
images are present in the private registry and can be signed.
The platform source is rendered with the release public key and signed with
the separate platform key. One signed platform artefact contains the cloud
layout at `./infrastructure`, `./policies`, `./egress/direct` and
`./egress/proxy`, and the corresponding Azure Local and Azure Local test
layouts under `./azure-local` and `./azure-local-test`. Empty roots are
published as empty Kustomizations. Rendered workload manifests are published
with digest-pinned unit images, the migration provisioning job is annotated
with the release version, and each namespace selected by the cloud site has a
directory in the release artefact. The `release-check` namespace contains a
`release-marker` ConfigMap whose version is replaced during preparation.
Alongside the signed release, the build publishes an invalid copy tagged
`<version>-invalid` with that marker changed to `<version>-invalid`. A
temporary cosign key signs only this copy; its key directory is mode 700 and
the key never leaves the build machine's temporary directory.

The build also publishes two admission probe copies, both signed with the
release key. The `<version>-admission-image` copy adds a restricted Pod that
uses the digest pinned `decision-service` image in the `release-check`
namespace. The `<version>-admission-policy` copy adds `restrict-unit-images`
with its validation action set to `Audit`. Signing these probes with the
release key lets the test exercise admission and the workload Flux identity
after release signature verification has succeeded. Their tags and digests are
included in the release summary and compact receipt.

The default version combines the first seven characters of the Git commit with
the UTC date and time in `YYYYMMDDHHMM` form. The tool summary includes the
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
    expires: <expiry-date>
```

Expired or malformed exceptions do not suppress a finding. Do not add a sample
exception to the file.

Cosign 3 signs and attests images with classic signatures by passing
`--use-signing-config=false --new-bundle-format=false --tlog-upload=false`,
because Kyverno verifies the images at admission. The platform, release,
invalid and admission probe artefacts receive two signatures with the same
key, both without a transparency log entry: a classic signature and a Sigstore
bundle (`--use-signing-config=false --tlog-upload=false`). The Flux version of
the cluster extension reported no matching signature for an artefact that
carried only a classic signature. The first two flags are deprecated and will
be removed in cosign 4. Keep cosign on 3.x until Kyverno image verification
accepts key-signed bundles.

The command publishes the full `releases/summary:<version>` and prints only a
compact receipt as its final line: version, commit, image digests by
repository, per-image severity counts and the platform, release, invalid copy
and admission probe artefact digests. The hosted
Run Command response is limited to 4,096 bytes. `cp_release_summary` reads the
site fields from the full summary on the build machine;
`cp_release_images` reads the four cloud-zone image references. Both return
only the fields their deployment commands need.

Run Command returns standard output and standard error together, and the command accepts only the status lines of its scripts. `tools.sh` therefore writes the installation output to `tools.log` in the tool directory on the machine and prints one status line. When a step of `tools.sh` or of `build-release.sh` fails, the script prints the last five lines of that step's output, each shortened to 240 characters and with anything that looks like a token replaced, before the line of the failed step, and `./deploy.sh build-release` shows them with the name of the step.

The operation has an 85-minute deadline. Allow that full budget for the first
uncached build, which downloads tools and builds all images. Later builds keep
the tools and Docker layers on the machine's disk and should take less time;
the actual duration depends on changed layers and scan database updates. The
build-machine operation cannot be benchmarked by the pull request checks.

---

Reviewed and curated with the help of AI.
