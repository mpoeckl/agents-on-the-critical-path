#!/usr/bin/env bash
# Run infrastructure validation without Azure access.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
export PATH="$root/.tools/bin:$PATH"
failures=0
log_file="$(mktemp)"
trap 'rm -f "$log_file"' EXIT

run_part() {
  local name="$1"
  shift
  : > "$log_file"
  if [ "$name" = "Infrastructure tests" ]; then
    if "$@" 2>&1 | tee "$log_file"; then
      return
    else
      local status=$?
      printf 'failed: %s (exit %s)\n' "$name" "$status"
      failures=1
      return
    fi
  fi
  if "$@" >"$log_file" 2>&1; then
    if [ "$name" = "Infrastructure tests" ] || grep -q '^skipped:' "$log_file"; then
      cat "$log_file"
    else
      printf 'passed: %s\n' "$name"
    fi
  else
    local status=$?
    cat "$log_file" >&2
    # Only Bicep's restore errors mean that a module could not be restored; any other failure,
    # such as a test that prints a module reference, keeps its own output above.
    if grep -Eq 'Error BCP(192|062|104):' "$log_file" && grep -q 'mcr.microsoft.com' "$log_file"; then
      local module
      module="$(grep -E 'Error BCP(192|062|104):' "$log_file" |
        grep -Eo 'br:mcr\.microsoft\.com[^[:space:]\"'\'']+' | head -n 1 || true)"
      printf 'module restore failed: %s\n' "${module:-mcr.microsoft.com module}" >&2
    fi
    printf 'failed: %s (exit %s)\n' "$name" "$status"
    failures=1
  fi
}

run_bicep() {
  local output status=0
  output="$(bicep "$@" 2>&1)" || status=$?
  if [ -n "$output" ] || [ "$status" -ne 0 ]; then
    printf 'Bicep %s: %s\n%s\n' "$1" "$2" "$output"
  fi
  if [ "$status" -ne 0 ] || grep -Eiq '(^|[[:space:]:])warning([[:space:]:]|$)' <<<"$output"; then
    return 1
  fi
}

check_bicep() {
  local -a mains=() params=()
  mapfile -d '' mains < <(find infra -type f -name '*.bicep' -print0)
  mapfile -d '' params < <(find infra -type f -name '*.bicepparam' -print0)
  if [ "${#mains[@]}" -eq 0 ] && [ "${#params[@]}" -eq 0 ]; then
    echo "skipped: Bicep build and lint"
    return
  fi
  command -v bicep >/dev/null
  local file failed=0
  for file in "${mains[@]}"; do
    run_bicep build "$file" --outfile /dev/null || failed=1
    run_bicep lint "$file" || failed=1
  done
  for file in "${params[@]}"; do
    run_bicep build-params "$file" --outfile /dev/null || failed=1
  done
  return "$failed"
}

check_kustomize() {
  local -a directories=()
  local file directory skip_values
  while IFS= read -r -d '' file; do
    directory="${file%/*}"
    [ "$directory" = "deploy/inner-loop" ] && continue
    grep -Eq '^[[:space:]]*kind:[[:space:]]*Kustomization[[:space:]]*$' "$file" || continue
    directories+=("$directory")
  done < <(find deploy -type f -name kustomization.yaml -print0)
  if [ "${#directories[@]}" -eq 0 ]; then
    echo "skipped: Kustomize build and kubeconform"
    return
  fi
  command -v kustomize >/dev/null
  command -v kubeconform >/dev/null
  skip_values="$(grep -Ev '^[[:space:]]*(#|$)' deploy/kubeconform-skip.txt | paste -sd, -)"
  local -a skip_args=()
  [ -z "$skip_values" ] || skip_args=(-skip "$skip_values")
  for directory in "${directories[@]}"; do
    kustomize build --load-restrictor LoadRestrictionsNone "$directory" |
      kubeconform -strict -summary -ignore-missing-schemas=false \
        -kubernetes-version 1.35.0 -schema-location default \
        -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
        "${skip_args[@]}"
  done
}

check_shell() {
  local -a files=(deploy.sh)
  local directory file
  for directory in scripts/azure-ops.d scripts/build scripts/tier-a infra; do
    [ -d "$directory" ] || continue
    while IFS= read -r -d '' file; do files+=("$file"); done \
      < <(find "$directory" -type f -name '*.sh' -print0)
  done
  while IFS= read -r -d '' file; do files+=("$file"); done \
    < <(find scripts -maxdepth 1 -type f -name '*.sh' -print0)
  if [ "${#files[@]}" -eq 0 ]; then
    echo "skipped: ShellCheck"
    return
  fi
  uvx --from shellcheck-py==0.11.0.1 shellcheck --severity=warning "${files[@]}"
}

run_part "Bicep build and lint" check_bicep
run_part "Kustomize build and kubeconform" check_kustomize
run_part "ShellCheck" check_shell
run_part "Infrastructure tests" env INFRA_TOOLS_REQUIRED=1 uv run pytest tests/infra -q \
  -n auto --dist loadgroup --durations=15 -o faulthandler_timeout=300

exit "$failures"
