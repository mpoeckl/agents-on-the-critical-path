#!/usr/bin/env bash
set -euo pipefail

tool_dir="${CP_BUILD_TOOLS_DIR:-/var/lib/critical-path-build}"
bin_dir="$tool_dir/bin"
mkdir -p "$bin_dir"
export DEBIAN_FRONTEND=noninteractive
export HOME="${HOME:-/root}"

# Run Command hands standard output and standard error to the caller, which accepts only the
# status lines of this script. Package managers write notices to standard error (for example
# when the _apt user cannot read a local package file), so the installation output goes to a
# log on the machine. A failure adds the last lines of that log, shortened and without
# anything that looks like a token, before its status line.
exec 3>&1 >"$tool_dir/tools.log" 2>&1
report_failure() {
  local status=$?
  if [ "$status" -ne 0 ]; then
    tail -n 5 "$tool_dir/tools.log" | cut -c1-240 |
      sed -E 's/eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+)*/<token>/g; s/[A-Za-z0-9+\/=_-]{40,}/<redacted>/g' |
      sed 's/^/build-tools: | /' >&3
    printf 'build-tools: failed\n' >&3
  fi
}
trap report_failure EXIT

missing=()
for package in docker.io git jq; do
  command -v "${package/docker.io/docker}" >/dev/null 2>&1 || missing+=("$package")
done
if [ "${#missing[@]}" -gt 0 ]; then
  apt-get update >/dev/null
  apt-get install -y --no-install-recommends "${missing[@]}" >/dev/null
fi

install_archive_tool() {
  local name="$1" version="$2" checksum="$3" url="$4" member="$5" version_args="$6"
  local destination="$bin_dir/$name" download output version_pattern
  version_pattern="${version//./\\.}"
  if [ -x "$destination" ]; then
    output="$("$destination" $version_args 2>&1 || true)"
    if [[ "$output" =~ (^|[^[:alnum:].])v?${version_pattern}([^[:alnum:].]|$) ]]; then
      return
    fi
  fi

  download="$(mktemp "$tool_dir/$name.XXXXXX")"
  curl --fail --location --silent --show-error "$url" --output "$download"
  printf '%s  %s\n' "$checksum" "$download" | sha256sum --check --status || {
    echo "$name checksum mismatch"
    return 1
  }
  if [ -n "$member" ]; then
    tar -xzf "$download" -C "$tool_dir" "$member"
    install -m 0755 "$tool_dir/$member" "$destination"
    rm -f "$tool_dir/$member"
  else
    install -m 0755 "$download" "$destination"
  fi
  rm -f "$download"
  output="$("$destination" $version_args 2>&1)" || {
    echo "$name did not run its version command"
    return 1
  }
  [[ "$output" =~ (^|[^[:alnum:].])v?${version_pattern}([^[:alnum:].]|$) ]] || {
    echo "$name did not report version $version"
    return 1
  }
}

if ! dpkg-query -W -f='${Version}' azure-cli 2>/dev/null | grep -Fxq '2.94.0-1~noble'; then
  package="$(mktemp "$tool_dir/azure-cli.XXXXXX.deb")"
  # apt reads a local package file as the _apt user.
  chmod 0644 "$package"
  curl --fail --location --silent --show-error \
    'https://packages.microsoft.com/repos/azure-cli/pool/main/a/azure-cli/azure-cli_2.94.0-1~noble_amd64.deb' \
    --output "$package"
  printf '%s  %s\n' \
    '828683c0e853bbfaf27c35b3d24ed04c5d378571a010dd5f0a86e4b7904d2fa9' "$package" |
    sha256sum --check --status || {
    echo "azure-cli checksum mismatch"
    exit 1
  }
  apt-get install -y --no-install-recommends "$package" >/dev/null
  rm -f "$package"
fi

install_archive_tool cosign 3.1.6 \
  318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6 \
  https://github.com/sigstore/cosign/releases/download/v3.1.6/cosign-linux-amd64 "" version
install_archive_tool flux 2.10.1 \
  967365ff84aabc97871827ff33713ef0c09f62dd83c18759e3a5e39adcea9285 \
  https://github.com/fluxcd/flux2/releases/download/v2.10.1/flux_2.10.1_linux_amd64.tar.gz \
  flux --version
install_archive_tool oras 1.4.0 \
  d8e1dce2fd8ce996f1d901845b688eb0cf505a6082897606f053825bb47935d1 \
  https://github.com/oras-project/oras/releases/download/v1.4.0/oras_1.4.0_linux_amd64.tar.gz \
  oras version
install_archive_tool kustomize 5.8.3 \
  cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61 \
  'https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv5.8.3/kustomize_v5.8.3_linux_amd64.tar.gz' \
  kustomize version
install_archive_tool trivy 0.77.0 \
  c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6 \
  https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz \
  trivy version

export PATH="$bin_dir:$PATH"
systemctl start docker >/dev/null 2>&1 || true
docker_version="$(dpkg-query -W -f='${Version}' docker.io)"
git_version="$(dpkg-query -W -f='${Version}' git)"
jq_version="$(dpkg-query -W -f='${Version}' jq)"
azure_cli_version="$(az version --query '"azure-cli"' --output tsv)"
jq -n -c \
  --arg docker_version "$docker_version" --arg git "$git_version" --arg jq "$jq_version" \
  --arg azure_cli "$azure_cli_version" --arg cosign 3.1.6 --arg flux 2.10.1 \
  --arg oras 1.4.0 --arg kustomize 5.8.3 --arg trivy 0.77.0 \
  '{"docker.io":$docker_version,git:$git,jq:$jq,"azure-cli":$azure_cli,cosign:$cosign,flux:$flux,oras:$oras,kustomize:$kustomize,trivy:$trivy}' \
  >"$tool_dir/versions.json"
printf 'build-tools: ready\n' >&3
