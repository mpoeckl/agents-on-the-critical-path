#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints the last
# lines of the newest pod of every job that has not succeeded, then the last error lines of
# each other container that is not ready or has restarted, first in the platform and
# application namespaces and then in the extension namespaces, with identifiers, addresses,
# tokens and long encoded values masked. Run Command returns at most 4,096 bytes of output,
# so jobs, containers and lines are limited.
set -u
extension_namespaces='flux-system kube-system azure-arc gatekeeper-system'
namespaces=''
for namespace in $(k3s kubectl get namespaces -o jsonpath='{.items[*].metadata.name}' 2>/dev/null); do
  case " $extension_namespaces calico-system tigera-operator default kube-public kube-node-lease " in
    *" $namespace "*) ;;
    *) namespaces="$namespaces $namespace" ;;
  esac
done
namespaces="$namespaces $extension_namespaces"
mask() {
  sed -u -E \
    -e 's/eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}/<token>/g' \
    -e 's/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/<id>/g' \
    -e 's/([0-9]{1,3}\.){3}[0-9]{1,3}/<ip>/g' \
    -e 's/[A-Za-z0-9+\/=_-]{48,}/<data>/g' |
    stdbuf -oL cut -c1-160
}
# The job's own log lines are content-free status lines, so every line is shown, not only
# error lines; a job whose pods were removed (for example after its deadline) has no pod.
echo 'jobs not succeeded (namespace, job, newest pod phase, last lines):'
k3s kubectl get jobs -A -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.name}{" active="}{.status.active}{" succeeded="}{.status.succeeded}{" failed="}{.status.failed}{" reason="}{.status.conditions[?(@.type=="Failed")].reason}{"\n"}{end}' 2>/dev/null |
  grep -Ev ' succeeded=[1-9]' | head -n 3 |
  while read -r namespace job _; do
    [ -n "${job:-}" ] || continue
    newest="$(k3s kubectl get pods -n "$namespace" -l "job-name=$job" \
      --sort-by=.metadata.creationTimestamp \
      -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.phase}{"\n"}{end}' \
      </dev/null 2>/dev/null | tail -n 1)"
    pod="${newest%% *}"
    phase="${newest#* }"
    if [ -z "$newest" ]; then
      printf '%s %s (no pod)\n' "$namespace" "$job"
      continue
    fi
    printf '%s %s (%s):\n' "$namespace" "$job" "$phase"
    k3s kubectl logs -n "$namespace" "$pod" --tail=40 </dev/null 2>/dev/null |
      grep -v '^[[:space:]]*$' | tail -n 3 | mask | sed -u 's/^/  /'
  done
# The template variable is for kubectl, not for the shell.
# shellcheck disable=SC2016
containers() {
  k3s kubectl get pods -n "$1" -o go-template='{{range .items}}{{$pod := .metadata.name}}{{$owner := "none"}}{{range .metadata.ownerReferences}}{{$owner = .kind}}{{end}}{{range .status.containerStatuses}}{{$pod}} {{.name}} {{.ready}} {{.restartCount}} {{$owner}}{{"\n"}}{{end}}{{end}}' 2>/dev/null
}
echo 'containers (namespace, container, last error lines):'
shown=0
for namespace in $namespaces; do
  while read -r pod container ready restarts owner; do
    [ -n "${pod:-}" ] || continue
    [ "${owner:-none}" != Job ] || continue
    [ "$ready" = false ] || [ "${restarts:-0}" != 0 ] || continue
    [ "$shown" -lt 4 ] || break 2
    shown=$((shown + 1))
    previous=()
    [ "${restarts:-0}" = 0 ] || previous=(--previous)
    printf '%s %s:\n' "$namespace" "$container"
    k3s kubectl logs -n "$namespace" "$pod" -c "$container" "${previous[@]}" --tail=400 2>/dev/null |
      grep -iE 'error|fail|fatal|denied|unauthori|forbidden|timeout|refused|unable|cannot' |
      tail -n 2 | mask | sed -u 's/^/  /'
  done < <(containers "$namespace")
done
[ "$shown" -gt 0 ] || echo 'no container is failing'
