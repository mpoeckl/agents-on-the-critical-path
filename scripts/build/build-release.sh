#!/usr/bin/env bash
set -euo pipefail
# Run Command returns standard error separately, and the command reads only standard output:
# messages of the shell itself therefore go to standard output, where the command shows them.
exec 2>&1

if [ "$#" -ne 8 ]; then
  echo "build-release: arguments invalid"
  exit 1
fi

repository_url="$1"
commit="$2"
version="$3"
registry="$4"
key_vault="$5"
release_key="$6"
platform_key="$7"
client_id="$8"
tool_dir="${CP_BUILD_TOOLS_DIR:-/var/lib/critical-path-build}"
export PATH="$tool_dir/bin:$PATH"
export AZURE_CLIENT_ID="$client_id"
export HOME="${HOME:-/root}"

if [[ ! "$repository_url" =~ ^https://[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(\.git)?$ ]] ||
  [[ ! "$commit" =~ ^[0-9a-f]{40}$ ]] ||
  [[ ! "$version" =~ ^[0-9a-f]{7,40}-[0-9]+$ ]] ||
  [[ ! "$registry" =~ ^[a-z0-9-]+\.azurecr\.io$ ]] ||
  [[ ! "$key_vault" =~ ^[A-Za-z0-9-]{3,24}$ ]] ||
  [[ ! "$release_key" =~ ^[A-Za-z0-9-]+$ ]] ||
  [[ ! "$platform_key" =~ ^[A-Za-z0-9-]+$ ]] ||
  [[ ! "$client_id" =~ ^[0-9a-fA-F-]{36}$ ]] ||
  [ ! -r "$tool_dir/versions.json" ]; then
  echo "build-release: arguments invalid"
  exit 1
fi

work="$(mktemp -d "$tool_dir/release.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
mkdir -m 700 "$work/docker"
chmod 700 "$work/docker"
export DOCKER_CONFIG="$work/docker"
repository="$work/source"
release_dir="$work/release"
platform_dir="$work/platform"
platform_source="$work/platform-source"
release_key_uri="azurekms://${key_vault}.vault.azure.net/${release_key}"
platform_key_uri="azurekms://${key_vault}.vault.azure.net/${platform_key}"
images_file="$work/images.tsv"
scans_file="$work/scans.tsv"
third_party_file="$work/third-party.txt"
image_names=(
  action-executor boundary-gateway connector-host decision-service evaluation-runner
  exchange-relay notification-service partner-exchange tool-gateway workflow-host
)

# Prints the last lines of a failed step's output, shortened and without anything that looks
# like a token, so that a failure can be diagnosed from the result of the operation.
step_diagnostics() {
  tail -n 5 "$work/step.log" | cut -c1-240 |
    sed -E 's/eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+)*/<token>/g; s/[A-Za-z0-9+\/=_-]{40,}/<redacted>/g' |
    sed 's/^/build-release: | /'
}

run_step() {
  local name="$1"
  shift
  printf 'build-release: %s\n' "$name"
  if ! "$@" >"$work/step.log" 2>&1; then
    step_diagnostics
    printf 'build-release: %s failed\n' "$name"
    exit 1
  fi
}

source_repository() {
  git init -q "$repository" || return 1
  git -C "$repository" remote add origin "$repository_url" || return 1
  git -C "$repository" fetch --quiet --depth 1 origin "$commit" || return 1
  git -C "$repository" checkout --quiet --detach FETCH_HEAD || return 1
  [ "$(git -C "$repository" rev-parse HEAD)" = "$commit" ] || return 1
}

# Prints how the registry's login server resolves on this machine (private, public or none) and
# whether it answers HTTPS, without addresses, so that a failed login can be told apart as a
# name resolution, private endpoint or registry fault.
registry_path_state() {
  local addresses address state=none
  addresses="$(timeout 5 getent ahostsv4 "$registry" 2>/dev/null | awk '{ print $1 }' |
    sort -u)" || addresses=""
  while IFS= read -r address; do
    [ -n "$address" ] || continue
    case "$address" in
      10.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].*)
        [ "$state" = public ] || state=private
        ;;
      *) state=public ;;
    esac
  done <<<"$addresses"
  printf 'registry login server resolves: %s\n' "$state"
  if curl --silent --output /dev/null --connect-timeout 10 --max-time 15 --proto '=https' \
    "https://$registry/v2/" 2>/dev/null; then
    printf 'registry login server answers HTTPS: yes\n'
  else
    printf 'registry login server answers HTTPS: no\n'
  fi
}

# Builds and summary reads were refused the registry login for some minutes while a rerun
# passed, so the login is repeated up to CP_REGISTRY_LOGIN_ATTEMPTS (default 5) times,
# CP_REGISTRY_LOGIN_PAUSE (default 20) seconds apart. A final failure prints the state of the
# path to the registry and the number of attempts.
login_registry() {
  az login --identity --client-id "$client_id" --allow-no-subscriptions --output none || return 1
  local token="" attempt=1
  local attempts="${CP_REGISTRY_LOGIN_ATTEMPTS:-5}" pause="${CP_REGISTRY_LOGIN_PAUSE:-20}"
  [[ "$attempts" =~ ^[1-9][0-9]?$ ]] || attempts=5
  [[ "$pause" =~ ^[0-9]{1,3}$ ]] || pause=20
  while :; do
    token="$(az acr login --name "${registry%%.*}" --expose-token --query accessToken \
      --output tsv --only-show-errors)" || token=""
    [ -z "$token" ] || break
    if (( attempt >= attempts )); then
      registry_path_state
      printf 'registry login attempts: %s\n' "$attempt"
      return 1
    fi
    attempt=$((attempt + 1))
    sleep "$pause"
  done
  printf '%s' "$token" | docker login "$registry" --username 00000000-0000-0000-0000-000000000000 \
    --password-stdin >/dev/null || return 1
  printf '%s' "$token" | oras login "$registry" \
    --username 00000000-0000-0000-0000-000000000000 --password-stdin >/dev/null || return 1
}

build_images() {
  : >"$images_file"
  local repository_name dockerfile service extra image digest_ref digest
  local -A seen=()
  while read -r repository_name dockerfile service extra; do
    [ -n "$repository_name" ] || continue
    [ -z "${extra:-}" ] || return 1
    [[ "$repository_name" =~ ^[a-z0-9-]+$ ]] || return 1
    [[ "$service" =~ ^[a-z0-9-]+$ ]] || return 1
    [[ "$dockerfile" =~ ^[A-Za-z0-9_./-]+$ ]] || return 1
    [ -z "${seen[$repository_name]:-}" ] || return 1
    seen[$repository_name]=true
    [ -f "$repository/$dockerfile" ] || return 1
    image="$registry/$repository_name:$version"
    docker build --file "$repository/$dockerfile" --build-arg "SERVICE=$service" \
      --tag "$image" "$repository" || return 1
    docker push "$image" || return 1
    digest_ref="$(docker image inspect --format='{{index .RepoDigests 0}}' "$image")" || return 1
    [[ "$digest_ref" == "$registry/$repository_name@sha256:"* ]] || return 1
    digest="${digest_ref##*@}"
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    printf '%s\t%s\n' "$repository_name" "$digest_ref" >>"$images_file"
  done <"$repository/scripts/build/images.txt"
  [ "$(wc -l <"$images_file")" -ge "${#image_names[@]}" ]
  for repository_name in "${image_names[@]}"; do
    grep -q "^${repository_name}"$'\t' "$images_file" || return 1
  done
}

scan_images() {
  : >"$scans_file"
  local repository_name digest_ref sbom scan counts
  while IFS=$'\t' read -r repository_name digest_ref; do
    sbom="$work/$repository_name.spdx.json"
    scan="$work/$repository_name.scan.json"
    trivy image --format spdx-json --output "$sbom" "$digest_ref" || return 1
    trivy image --scanners vuln --format json --output "$scan" --exit-code 0 "$digest_ref" ||
      return 1
    python3 - "$repository/scripts/build/vulnerability-exceptions.yaml" "$scan" <<'PY'
import datetime
import json
import re
import sys

exceptions_path, report_path = sys.argv[1:]
lines = open(exceptions_path, encoding="utf-8").read().splitlines()
exceptions = {}
if lines != ["exceptions: []"]:
    if not lines or lines[0] != "exceptions:":
        raise SystemExit(1)
    current = None
    for line in lines[1:]:
        if not line.strip():
            continue
        match = re.fullmatch(r"  - vulnerability: (CVE-[A-Za-z0-9.-]+)", line)
        if match:
            current = match.group(1)
            if current in exceptions:
                raise SystemExit(1)
            exceptions[current] = {}
            continue
        match = re.fullmatch(r"    (reason|expires): (.+)", line)
        if not match or current is None:
            raise SystemExit(1)
        key, value = match.groups()
        if key in exceptions[current]:
            raise SystemExit(1)
        value = value.strip().strip("\"'")
        if not value:
            raise SystemExit(1)
        exceptions[current][key] = value
    for record in exceptions.values():
        if set(record) != {"reason", "expires"}:
            raise SystemExit(1)
        try:
            datetime.date.fromisoformat(record["expires"])
        except ValueError:
            raise SystemExit(1) from None

with open(report_path, encoding="utf-8") as source:
    report = json.load(source)
today = datetime.date.today()
for result in report.get("Results", []):
    for vulnerability in result.get("Vulnerabilities") or []:
        if vulnerability.get("Severity") != "CRITICAL" or not vulnerability.get("FixedVersion"):
            continue
        identifier = vulnerability.get("VulnerabilityID")
        exception = exceptions.get(identifier, {})
        try:
            expiry = datetime.date.fromisoformat(exception.get("expires", ""))
        except ValueError:
            raise SystemExit(1) from None
        if not exception.get("reason") or expiry < today:
            raise SystemExit(1)
PY
            if [ "$?" -ne 0 ]; then
              return 1
            fi
            counts="$(jq -c '
      [.Results[]?.Vulnerabilities[]?.Severity // empty] as $severity
      | {CRITICAL:([$severity[] | select(. == "CRITICAL")] | length),
         HIGH:([$severity[] | select(. == "HIGH")] | length),
         MEDIUM:([$severity[] | select(. == "MEDIUM")] | length),
         LOW:([$severity[] | select(. == "LOW")] | length),
         UNKNOWN:([$severity[] | select(. == "UNKNOWN")] | length)}
    ' "$scan")" || return 1
    printf '%s\t%s\n' "$repository_name" "$counts" >>"$scans_file"
  done <"$images_file"
}

prepare_release() {
  local source_overlays="$repository/deploy/overlays/cloud" image_name image_digest
  local namespace directory kustomization output names_file="$work/namespaces.txt"
  mkdir -p "$work/deploy/overlays"
  cp -R "$source_overlays" "$work/deploy/overlays/cloud"
  cp -R "$repository/deploy/base" "$work/deploy/base"
  cp -R "$repository/config" "$work/config"
  source_overlays="$work/deploy/overlays/cloud"
  while IFS=$'\t' read -r image_name digest_ref; do
    image_digest="${digest_ref##*@}"
    while IFS= read -r -d '' kustomization; do
      directory="${kustomization%/kustomization.yaml}"
      (
        cd "$directory"
        kustomize edit set image "$image_name=\${SITE_REGISTRY}/${image_name}@${image_digest}"
      ) || return 1
    done < <(find "$source_overlays" -mindepth 2 -maxdepth 2 -type f \
      -name kustomization.yaml -print0)
  done <"$images_file"
  python3 - "$repository/infra/sites/cloud/main.bicep" "$source_overlays/local-data/provisioning.yaml" \
    "$source_overlays/release-check/release-marker.yaml" \
    "$version" "$names_file" <<'PY'
import re
import sys

site_path, provisioning_path, marker_path, version, namespaces_path = sys.argv[1:]
site = open(site_path, encoding="utf-8").read()
match = re.search(r"applicationNamespaces:\s*\[(.*?)\]", site, re.S)
if not match:
    raise SystemExit(1)
namespaces = re.findall(r"'([a-z0-9-]+)'", match.group(1))
if not namespaces or len(namespaces) != len(set(namespaces)):
    raise SystemExit(1)
with open(namespaces_path, "w", encoding="utf-8") as output:
    output.write("\n".join(namespaces) + "\n")

path = provisioning_path
text = open(path, encoding="utf-8").read()
needle = "      labels:\n        app.kubernetes.io/name: provision-local"
replacement = (
    "      annotations:\n"
    f"        critical-path/release: {version}\n"
    "      labels:\n"
    "        app.kubernetes.io/name: provision-local"
)
if text.count(needle) != 1:
    raise SystemExit(1)
open(path, "w", encoding="utf-8").write(text.replace(needle, replacement))

path = marker_path
text = open(path, encoding="utf-8").read()
needle = "  version: unreleased"
if text.count(needle) != 1:
    raise SystemExit(1)
open(path, "w", encoding="utf-8").write(text.replace(needle, f"  version: {version}"))
PY
  if [ "$?" -ne 0 ]; then
    return 1
  fi

  mkdir -p "$release_dir" || return 1
  while IFS= read -r namespace; do
    directory="$source_overlays/$namespace"
    output="$release_dir/$namespace"
    mkdir -p "$output"
    if [ -f "$directory/kustomization.yaml" ]; then
      kustomize build --load-restrictor LoadRestrictionsNone "$directory" \
        >"$output/resources.yaml" || return 1
      cat >"$output/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
- resources.yaml
YAML
      [ "$?" -eq 0 ] || return 1
    else
      cat >"$output/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources: []
YAML
      [ "$?" -eq 0 ] || return 1
    fi
  done <"$names_file"

  while IFS= read -r -d '' kustomization; do
    directory="${kustomization%/kustomization.yaml}"
    namespace="${directory##*/}"
    grep -Fxq "$namespace" "$names_file" && continue
    output="$release_dir/$namespace"
    mkdir -p "$output" || return 1
    kustomize build --load-restrictor LoadRestrictionsNone "$directory" \
      >"$output/resources.yaml" || return 1
    cat >"$output/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
- resources.yaml
YAML
    [ "$?" -eq 0 ] || return 1
  done < <(find "$source_overlays" -mindepth 2 -maxdepth 2 -type f \
    -name kustomization.yaml -print0)

  : >"$third_party_file"
  grep -hEo 'image:[[:space:]]*[^[:space:]"]+' "$release_dir"/*/resources.yaml 2>/dev/null |
    sed -E 's/^[^:]+:[[:space:]]*//' |
    sed "s#^\${SITE_REGISTRY}#${registry}#" |
    grep -E "^${registry}/thirdparty/.+@sha256:[0-9a-f]{64}$" |
    sort -u >"$third_party_file" || true
  grep -q . "$third_party_file" || return 1
}

sign_images() {
  local repository_name digest_ref sbom
  while IFS=$'\t' read -r repository_name digest_ref; do
    sbom="$work/$repository_name.spdx.json"
    cosign sign --yes --use-signing-config=false --new-bundle-format=false \
      --tlog-upload=false --key "$release_key_uri" "$digest_ref" || return 1
    cosign attest --yes --use-signing-config=false --new-bundle-format=false \
      --tlog-upload=false --key "$release_key_uri" --type spdxjson \
      --predicate "$sbom" "$digest_ref" || return 1
  done <"$images_file"
  while IFS= read -r digest_ref; do
    cosign sign --yes --use-signing-config=false --new-bundle-format=false \
      --tlog-upload=false --key "$release_key_uri" "$digest_ref" || return 1
  done <"$third_party_file"
}

# Signs an OCI artefact of the cluster configuration twice with the same key: a classic
# signature and a Sigstore bundle, both without a transparency log entry. The Flux version
# of the cluster extension reported no matching signature for classic signatures alone.
sign_artifact() {
  local key="$1" reference="$2"
  cosign sign --yes --use-signing-config=false --new-bundle-format=false \
    --tlog-upload=false --key "$key" "$reference" || return 1
  cosign sign --yes --use-signing-config=false --tlog-upload=false \
    --key "$key" "$reference"
}

platform_artifact() {
  mkdir -p "$platform_source" "$platform_dir" || return 1
  cp -R "$repository/deploy/platform/." "$platform_source" || return 1
  cosign public-key --key "$release_key_uri" >"$work/release-public-key.pem" || return 1
  cosign public-key --key "$platform_key_uri" >"$work/platform-public-key.pem" || return 1
  cp "$work/release-public-key.pem" \
    "$platform_source/policies/admission/release-public-key.pem" || return 1
  cp -R "$platform_source/." "$platform_dir" || return 1
  rm -rf "$platform_dir/infrastructure" || return 1
  rm -rf "$platform_dir/policies" || return 1
  mkdir -p "$platform_dir/infrastructure" "$platform_dir/policies/admission" \
    "$platform_dir/egress/direct" "$platform_dir/egress/proxy" || return 1
  cp "$work/release-public-key.pem" "$platform_dir/policies/admission/release-public-key.pem" ||
    return 1
  rm -rf "$platform_dir/sites" "$platform_dir/components" || return 1
}

publish_platform() {
  local reference="$registry/releases/platform:$version" descriptor digest site destination directory
  for site in cloud azure-local azure-local-test; do
    destination="$platform_dir"
    if [ "$site" != cloud ]; then
      destination="$platform_dir/$site"
    fi
    for directory in infrastructure policies egress/direct egress/proxy; do
      mkdir -p "$destination/$directory" || return 1
      kustomize build --load-restrictor LoadRestrictionsNone \
        "$platform_source/sites/$site/$directory" >"$destination/$directory/resources.yaml" ||
        return 1
      if [ ! -s "$destination/$directory/resources.yaml" ]; then
        cat >"$destination/$directory/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources: []
YAML
        [ "$?" -eq 0 ] || return 1
        continue
      fi
      cat >"$destination/$directory/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
- resources.yaml
YAML
      [ "$?" -eq 0 ] || return 1
    done
  done
  flux push artifact "oci://$reference" --path="$platform_dir" \
    --source="$repository_url" --revision="$commit" || return 1
  descriptor="$(oras manifest fetch --descriptor "$reference")" || return 1
  digest="$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))' <<<"$descriptor")" ||
    return 1
  sign_artifact "$platform_key_uri" "$registry/releases/platform@$digest" || return 1
  printf '%s\n' "$digest" >"$work/platform.digest" || return 1
}

publish_release() {
  local reference="$registry/releases/local-zone:$version" descriptor digest
  flux push artifact "oci://$reference" --path="$release_dir" \
    --source="$repository_url" --revision="$commit" || return 1
  descriptor="$(oras manifest fetch --descriptor "$reference")" || return 1
  digest="$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))' <<<"$descriptor")" ||
    return 1
  sign_artifact "$release_key_uri" "$registry/releases/local-zone@$digest" || return 1
  printf '%s\n' "$digest" >"$work/release.digest" || return 1
}

publish_invalid_release() {
  local invalid_dir key_dir reference descriptor digest status=0
  invalid_dir="$(mktemp -d "$work/invalid-release.XXXXXX")" || return 1
  cp -R "$release_dir/." "$invalid_dir/" || return 1
  python3 - "$invalid_dir/release-check/resources.yaml" "$version" <<'PY' || return 1
import sys

path, version = sys.argv[1:]
with open(path, encoding="utf-8") as source:
    text = source.read()
needle = f"data:\n  version: {version}\n"
if text.count(needle) != 1:
    raise SystemExit(1)
with open(path, "w", encoding="utf-8") as output:
    output.write(text.replace(needle, f"data:\n  version: {version}-invalid\n"))
PY
  reference="$registry/releases/local-zone:$version-invalid"
  flux push artifact "oci://$reference" --path="$invalid_dir" \
    --source="$repository_url" --revision="$commit" || return 1
  descriptor="$(oras manifest fetch --descriptor "$reference")" || return 1
  digest="$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))' <<<"$descriptor")" ||
    return 1
  key_dir="$(mktemp -d "$work/invalid-key.XXXXXX")" || return 1
  chmod 700 "$key_dir" || return 1
  if ! COSIGN_PASSWORD='' cosign generate-key-pair --output-key-prefix "$key_dir/cosign"; then
    status=1
  elif ! COSIGN_PASSWORD='' sign_artifact "$key_dir/cosign.key" \
    "$registry/releases/local-zone@$digest"; then
    status=1
  fi
  rm -rf -- "$key_dir" || status=1
  [ "$status" -eq 0 ] || return 1
  printf '%s\n' "$digest" >"$work/invalid-release.digest" || return 1
}

prepare_admission_image_release() {
  local admission_dir="$work/admission-image-release" image_digest
  image_digest="$(awk -F '\t' '$1 == "decision-service" {sub(/^.*@/, "", $2); print $2}' \
    "$images_file")" || return 1
  [[ "$image_digest" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
  cp -R "$release_dir/." "$admission_dir" || return 1
  python3 - "$admission_dir/release-check/resources.yaml" "$admission_dir/release-check/kustomization.yaml" \
    "$version" "$version-admission-image" <<'PY' || return 1
import sys

resources_path, kustomization_path, version, probe_version = sys.argv[1:]
with open(resources_path, encoding="utf-8") as source:
    resources = source.read()
needle = f"data:\n  version: {version}\n"
if resources.count(needle) != 1:
    raise SystemExit(1)
with open(resources_path, "w", encoding="utf-8") as output:
    output.write(resources.replace(needle, f"data:\n  version: {probe_version}\n"))
with open(kustomization_path, encoding="utf-8") as source:
    kustomization = source.read()
needle = "resources:\n- resources.yaml\n"
if kustomization.count(needle) != 1:
    raise SystemExit(1)
with open(kustomization_path, "w", encoding="utf-8") as output:
    output.write(kustomization.replace(
        needle, "resources:\n- admission-probe.yaml\n- resources.yaml\nsortOptions:\n  order: fifo\n"
    ))
PY
  cat >"$admission_dir/release-check/admission-probe.yaml" <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: admission-probe
  namespace: release-check
  labels:
    app.kubernetes.io/part-of: critical-path
    critical-path/unit: release-check
spec:
  automountServiceAccountToken: false
  restartPolicy: Never
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    seccompProfile:
      type: RuntimeDefault
  containers:
  - name: probe
    image: \${SITE_REGISTRY}/decision-service@${image_digest}
    resources:
      requests:
        cpu: 10m
        memory: 16Mi
      limits:
        cpu: 100m
        memory: 64Mi
    securityContext:
      allowPrivilegeEscalation: false
      capabilities:
        drop:
        - ALL
      readOnlyRootFilesystem: true
      runAsNonRoot: true
      runAsUser: 10001
YAML
}

prepare_admission_policy_release() {
  local admission_dir="$work/admission-policy-release"
  cp -R "$release_dir/." "$admission_dir" || return 1
  python3 - "$admission_dir/release-check/resources.yaml" "$admission_dir/release-check/kustomization.yaml" \
    "$repository/deploy/platform/policies/admission/policies.yaml" \
    "$admission_dir/release-check/admission-policy.yaml" "$version" "$version-admission-policy" <<'PY' || return 1
import sys

resources_path, kustomization_path, policies_path, policy_path, version, probe_version = sys.argv[1:]
with open(resources_path, encoding="utf-8") as source:
    resources = source.read()
needle = f"data:\n  version: {version}\n"
if resources.count(needle) != 1:
    raise SystemExit(1)
with open(resources_path, "w", encoding="utf-8") as output:
    output.write(resources.replace(needle, f"data:\n  version: {probe_version}\n"))
with open(policies_path, encoding="utf-8") as source:
    documents = source.read().split("---")
policy = [
    document for document in documents
    if "kind: ValidatingPolicy" in document and "name: restrict-unit-images" in document
]
if len(policy) != 1:
    raise SystemExit(1)
document = policy[0]
needle = "validationActions: [Deny]"
if document.count(needle) != 1:
    raise SystemExit(1)
with open(policy_path, "w", encoding="utf-8") as output:
    output.write("---\n" + document.replace(needle, "validationActions: [Audit]"))
with open(kustomization_path, encoding="utf-8") as source:
    kustomization = source.read()
needle = "resources:\n- resources.yaml\n"
if kustomization.count(needle) != 1:
    raise SystemExit(1)
with open(kustomization_path, "w", encoding="utf-8") as output:
    output.write(kustomization.replace(
        needle, "resources:\n- admission-policy.yaml\n- resources.yaml\nsortOptions:\n  order: fifo\n"
    ))
PY
}

publish_admission_probe() {
  local artifact="$1" tag="$2" directory="$3" digest_file="$4"
  local reference="$registry/releases/local-zone:$tag" descriptor digest
  flux push artifact "oci://$reference" --path="$directory" \
    --source="$repository_url" --revision="$commit" || return 1
  descriptor="$(oras manifest fetch --descriptor "$reference")" || return 1
  digest="$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))' <<<"$descriptor")" ||
    return 1
  sign_artifact "$release_key_uri" "$registry/releases/local-zone@$digest" || return 1
  printf '%s\n' "$digest" >"$digest_file" || return 1
  printf '%s\n' "$tag" >"$work/admission-$artifact.tag" || return 1
}

publish_admission_image_release() {
  prepare_admission_image_release || return 1
  publish_admission_probe image "$version-admission-image" \
    "$work/admission-image-release" "$work/admission-image.digest"
}

publish_admission_policy_release() {
  prepare_admission_policy_release || return 1
  publish_admission_probe policy "$version-admission-policy" \
    "$work/admission-policy-release" "$work/admission-policy.digest"
}

publish_summary() {
  local images_json scans_json third_party_json summary_file platform_digest release_digest
  local invalid_release_digest admission_image_digest admission_policy_digest receipt
  local admission_image_tag admission_policy_tag
  images_json="$(jq -Rn 'reduce inputs as $line ({}; ($line | split("\t")) as $p | .[$p[0]] = $p[1])' \
    <"$images_file")" || return 1
  scans_json="$(jq -Rn 'reduce inputs as $line ({}; ($line | split("\t")) as $p | .[$p[0]] = ($p[1] | fromjson))' \
    <"$scans_file")" || return 1
  third_party_json="$(jq -Rn '[inputs] | map(select(length > 0))' <"$third_party_file")" ||
    return 1
  platform_digest="$(cat "$work/platform.digest")" || return 1
  release_digest="$(cat "$work/release.digest")" || return 1
  invalid_release_digest="$(cat "$work/invalid-release.digest")" || return 1
  admission_image_digest="$(cat "$work/admission-image.digest")" || return 1
  admission_policy_digest="$(cat "$work/admission-policy.digest")" || return 1
  admission_image_tag="$(cat "$work/admission-image.tag")" || return 1
  admission_policy_tag="$(cat "$work/admission-policy.tag")" || return 1
  summary_file="$work/summary.json"
  jq -n -c \
    --arg version "$version" --arg commit "$commit" \
    --arg platformRepository "oci://$registry/releases/platform" \
    --arg releaseRepository "oci://$registry/releases/local-zone" \
    --arg platformTag "$version" --arg platformDigest "$platform_digest" \
    --arg releaseTag "$version" --arg releaseDigest "$release_digest" \
    --arg invalidReleaseTag "$version-invalid" --arg invalidReleaseDigest "$invalid_release_digest" \
    --arg admissionImageTag "$admission_image_tag" --arg admissionImageDigest "$admission_image_digest" \
    --arg admissionPolicyTag "$admission_policy_tag" --arg admissionPolicyDigest "$admission_policy_digest" \
    --argjson images "$images_json" --argjson thirdPartySigned "$third_party_json" \
    --argjson scan "$scans_json" --slurpfile tools "$tool_dir/versions.json" \
    --rawfile platformPublicKey "$work/platform-public-key.pem" \
    --rawfile releasePublicKey "$work/release-public-key.pem" \
    '{version:$version,commit:$commit,images:$images,thirdPartySigned:$thirdPartySigned,
      scan:$scan,tools:$tools[0],platformRepository:$platformRepository,
      releaseRepository:$releaseRepository,
      platformArtefact:{tag:$platformTag,digest:$platformDigest},
      releaseArtefact:{tag:$releaseTag,digest:$releaseDigest},
      invalidReleaseArtefact:{tag:$invalidReleaseTag,digest:$invalidReleaseDigest},
      admissionProbeArtefacts:{
        image:{tag:$admissionImageTag,digest:$admissionImageDigest},
        policy:{tag:$admissionPolicyTag,digest:$admissionPolicyDigest}},
      platformPublicKey:$platformPublicKey,releasePublicKey:$releasePublicKey}' >"$summary_file" ||
    return 1
  (cd "$work" && oras push "$registry/releases/summary:$version" \
    summary.json:application/json) >/dev/null 2>&1 || return 1
  receipt="$(jq -n -c \
    --arg version "$version" \
    --arg platformArtefact "$platform_digest" --arg releaseArtefact "$release_digest" \
    --arg invalidReleaseArtefact "$invalid_release_digest" \
    --arg admissionImageTag "$admission_image_tag" --arg admissionImageDigest "$admission_image_digest" \
    --arg admissionPolicyTag "$admission_policy_tag" --arg admissionPolicyDigest "$admission_policy_digest" \
    --argjson images "$(jq -Rn 'reduce inputs as $line ({}; ($line | split("\t")) as $p | .[$p[0]] = ($p[1] | split("@")[-1]))' <"$images_file")" \
    --argjson scan "$(jq -Rn 'reduce inputs as $line ({}; ($line | split("\t")) as $p | .[$p[0]] = ($p[1] | fromjson | [.CRITICAL,.HIGH,.MEDIUM,.LOW,.UNKNOWN]))' <"$scans_file")" \
    '{version:$version,images:$images,scan:$scan,
      platformArtefact:$platformArtefact,releaseArtefact:$releaseArtefact,
      admissionProbeArtefacts:{
        image:{tag:$admissionImageTag,digest:$admissionImageDigest},
        policy:{tag:$admissionPolicyTag,digest:$admissionPolicyDigest}}}')" || return 1
  receipt="$(jq -c --arg invalidReleaseArtefact "$invalid_release_digest" \
    '. + {invalidReleaseArtefact:$invalidReleaseArtefact}' <<<"$receipt")" || return 1
  printf '%s\n' "$receipt"
}

run_step source source_repository
run_step login login_registry
run_step images build_images
run_step "scan and bill of materials" scan_images
run_step "prepare release artefact" prepare_release
run_step sign sign_images
run_step "platform artefact" platform_artifact
run_step "publish platform artefact" publish_platform
run_step "release artefact" publish_release
run_step "invalid release artefact" publish_invalid_release
run_step "admission image probe" publish_admission_image_release
run_step "admission policy probe" publish_admission_policy_release
printf 'build-release: summary\n'
if ! publish_summary >"$work/step.log" 2>&1; then
  step_diagnostics
  printf 'build-release: summary failed\n'
  exit 1
fi
cat "$work/step.log"
jq -r '
  (.images | to_entries[] | "BUILD_DIGEST images/\(.key)=\(.value)"),
  "BUILD_DIGEST platform=\(.platformArtefact.digest)",
  "BUILD_DIGEST release=\(.releaseArtefact.digest)",
  "BUILD_DIGEST invalid-release=\(.invalidReleaseArtefact.digest)",
  "BUILD_DIGEST admission-image=\(.admissionProbeArtefacts.image.digest)",
  "BUILD_DIGEST admission-policy=\(.admissionProbeArtefacts.policy.digest)",
  "BUILD_COMMIT \(.commit[0:12])"
' "$work/summary.json"
