#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints the last
# error lines of each container that is not ready or has restarted, first in the platform
# and application namespaces and then in the extension namespaces, with identifiers,
# addresses, tokens and long encoded values masked. Run Command returns at most 4,096
# bytes of output, so lines and containers are limited.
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
  sed -E \
    -e 's/eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}/<token>/g' \
    -e 's/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/<id>/g' \
    -e 's/([0-9]{1,3}\.){3}[0-9]{1,3}/<ip>/g' \
    -e 's/[A-Za-z0-9+\/=_-]{48,}/<data>/g' |
    cut -c1-160
}
# The template variable is for kubectl, not for the shell.
# shellcheck disable=SC2016
containers() {
  k3s kubectl get pods -n "$1" -o go-template='{{range .items}}{{$pod := .metadata.name}}{{range .status.containerStatuses}}{{$pod}} {{.name}} {{.ready}} {{.restartCount}}{{"\n"}}{{end}}{{end}}' 2>/dev/null
}
shown=0
for namespace in $namespaces; do
  while read -r pod container ready restarts; do
    [ -n "${pod:-}" ] || continue
    [ "$ready" = false ] || [ "${restarts:-0}" != 0 ] || continue
    [ "$shown" -lt 5 ] || break 2
    shown=$((shown + 1))
    previous=()
    [ "${restarts:-0}" = 0 ] || previous=(--previous)
    printf '%s %s:\n' "$namespace" "$container"
    k3s kubectl logs -n "$namespace" "$pod" -c "$container" "${previous[@]}" --tail=400 2>/dev/null |
      grep -iE 'error|fail|fatal|denied|unauthori|forbidden|timeout|refused|unable|cannot' |
      tail -n 3 | mask | sed 's/^/  /'
  done < <(containers "$namespace")
done
[ "$shown" -gt 0 ] || echo 'no container is failing'
