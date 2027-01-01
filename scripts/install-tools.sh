#!/usr/bin/env bash
# Install pinned infrastructure tools for offline pull request checks.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bin_dir="$root/.tools/bin"
mkdir -p "$bin_dir"
tmp_dir="$(mktemp -d "$root/.tools/install.XXXXXX")"
trap 'rm -rf "$tmp_dir"' EXIT

install_tool() {
  local name="$1" version="$2" checksum="$3" url="$4" archive_member="$5" version_args="$6"
  local download="$tmp_dir/$name.download" destination="$bin_dir/$name" output version_pattern
  version_pattern="${version//./\\.}"

  if [ -x "$destination" ]; then
    output="$("$destination" $version_args 2>&1 || true)"
    if [[ "$output" =~ (^|[^[:alnum:].])v?${version_pattern}([^[:alnum:].]|$) ]]; then
      printf '%s %s\n' "$name" "$version"
      return
    fi
  fi

  curl --fail --location --silent --show-error "$url" --output "$download"
  printf '%s  %s\n' "$checksum" "$download" | sha256sum --check --status || {
    echo "Checksum mismatch for $name $version" >&2
    return 1
  }

  if [ -n "$archive_member" ]; then
    tar -xzf "$download" -C "$tmp_dir" "$archive_member"
    mv "$tmp_dir/$archive_member" "$destination"
  else
    mv "$download" "$destination"
  fi
  chmod 0755 "$destination"
  output="$("$destination" $version_args 2>&1)"
  [[ "$output" =~ (^|[^[:alnum:].])v?${version_pattern}([^[:alnum:].]|$) ]] || {
    echo "Installed $name did not report version $version" >&2
    return 1
  }
  printf '%s %s\n' "$name" "$version"
}

install_tool bicep 0.50.24 \
  34ed5bae619f0f3ed2a131ea8b297a4a7236ca848ff31118a36732b52885a01f \
  https://github.com/Azure/bicep/releases/download/v0.50.24/bicep-linux-x64 "" "--version"
install_tool kustomize 5.8.3 \
  cb9e31198d3f63b44848bd0afc4c8efc56e6cfef9c93a4a39a211940e6decd61 \
  https://github.com/kubernetes-sigs/kustomize/releases/download/kustomize%2Fv5.8.3/kustomize_v5.8.3_linux_amd64.tar.gz \
  kustomize version
install_tool kubeconform 0.8.0 \
  9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883 \
  https://github.com/yannh/kubeconform/releases/download/v0.8.0/kubeconform-linux-amd64.tar.gz \
  kubeconform -v
install_tool flux 2.10.1 \
  967365ff84aabc97871827ff33713ef0c09f62dd83c18759e3a5e39adcea9285 \
  https://github.com/fluxcd/flux2/releases/download/v2.10.1/flux_2.10.1_linux_amd64.tar.gz \
  flux --version
