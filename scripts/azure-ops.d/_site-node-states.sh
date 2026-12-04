#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints the Flux
# sources and kustomizations that are not ready with their reason codes, the containers
# that are not ready or have restarted, and the Warning events, without messages. Run
# Command returns at most 4,096 bytes of output, so every list is limited.
set -u
namespaces="$(k3s kubectl get namespaces -o jsonpath='{.items[*].metadata.name}' 2>/dev/null)"
[ -n "$namespaces" ] ||
  namespaces='flux-system kube-system azure-arc gatekeeper-system calico-system tigera-operator'
mask() {
  sed -E \
    -e 's/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/<id>/g' \
    -e 's/([0-9]{1,3}\.){3}[0-9]{1,3}/<ip>/g' \
    -e 's/-[a-z0-9]{8,10}-[a-z0-9]{5}( |$)/-<pod>\1/g' |
    cut -c1-160
}
echo 'flux objects not ready (namespace, object, reason):'
for kind in ocirepositories.source.toolkit.fluxcd.io kustomizations.kustomize.toolkit.fluxcd.io; do
  k3s kubectl get "$kind" -A -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.kind}{"/"}{.metadata.name}{" ready="}{.status.conditions[?(@.type=="Ready")].status}{" reason="}{.status.conditions[?(@.type=="Ready")].reason}{"\n"}{end}' 2>/dev/null |
    grep -v ' ready=True ' || true
done | mask | head -n 12
echo 'containers not ready or restarted:'
for namespace in $namespaces; do
  k3s kubectl get pods -n "$namespace" -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{"'"$namespace"' "}{.name}{" ready="}{.ready}{" restarts="}{.restartCount}{" waiting="}{.state.waiting.reason}{" last="}{.lastState.terminated.reason}{"/"}{.lastState.terminated.exitCode}{"\n"}{end}{end}' 2>/dev/null |
    grep -Ev ' ready=true restarts=0 ' || true
done | mask | head -n 16
echo 'warning events (count, namespace, object, reason):'
k3s kubectl get events -A --field-selector type=Warning \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.involvedObject.kind}{"/"}{.involvedObject.name}{" "}{.reason}{"\n"}{end}' 2>/dev/null |
  mask | sort | uniq -c | sort -rn | head -n 12
