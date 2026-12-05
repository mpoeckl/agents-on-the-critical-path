#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints the init
# containers and containers of every namespace that are not ready or have restarted (repeated
# lines, such as the pods of a retried job, once with their count), the pods that cannot be
# scheduled, the messages of scheduling failures, the requests and limits allocated on the
# nodes, the jobs that have not succeeded, the pods of the monitoring agent, and the Warning
# events without messages; events that the Flux and container lines already show are left out.
# Run Command returns at most 4,096 bytes of output, so every list is limited.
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
echo 'containers not ready or restarted:'
for namespace in $namespaces; do
  k3s kubectl get pods -n "$namespace" -o jsonpath='{range .items[*]}{range .status.initContainerStatuses[*]}{"'"$namespace"' init:"}{.name}{" ready="}{.ready}{" restarts="}{.restartCount}{" waiting="}{.state.waiting.reason}{" last="}{.lastState.terminated.reason}{"/"}{.lastState.terminated.exitCode}{" now="}{.state.terminated.reason}{"\n"}{end}{range .status.containerStatuses[*]}{"'"$namespace"' "}{.name}{" ready="}{.ready}{" restarts="}{.restartCount}{" waiting="}{.state.waiting.reason}{" last="}{.lastState.terminated.reason}{"/"}{.lastState.terminated.exitCode}{" now="}{.state.terminated.reason}{"\n"}{end}{end}' 2>/dev/null |
    grep -Ev ' ready=true restarts=0 | now=Completed$' || true
done | mask |
  awk '$0 == previous { count++; next }
    NR > 1 { print (count > 1 ? count "x " : "") previous }
    { previous = $0; count = 1 }
    END { if (NR > 0) print (count > 1 ? count "x " : "") previous }' |
  head -n 24
echo 'pods not scheduled (namespace, pod, reason):'
k3s kubectl get pods -A --field-selector=status.phase=Pending \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.name}{" "}{.status.conditions[?(@.type=="PodScheduled")].reason}{"\n"}{end}' 2>/dev/null |
  grep -E ' Unschedulable$' | mask | head -n 6
echo 'scheduling failures (namespace, pod, message):'
k3s kubectl get events -A --field-selector type=Warning,reason=FailedScheduling \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.involvedObject.name}{" "}{.message}{"\n"}{end}' 2>/dev/null |
  mask | awk '!seen[$0]++' | tail -n 4
echo 'node allocation (resource, requests, limits):'
k3s kubectl describe nodes 2>/dev/null | sed -n '/^Allocated resources:/,/^Events:/p' |
  grep -E '^[[:space:]]+(cpu|memory)[[:space:]]' | sed -E 's/[[:space:]]+/ /g' | mask | head -n 4
echo 'jobs not succeeded (namespace, job, active, failed, reason):'
k3s kubectl get jobs -A -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.name}{" active="}{.status.active}{" succeeded="}{.status.succeeded}{" failed="}{.status.failed}{" reason="}{.status.conditions[?(@.type=="Failed")].reason}{"\n"}{end}' 2>/dev/null |
  grep -Ev ' succeeded=[1-9]' | sed -E 's/ succeeded=//' | mask | head -n 8
echo 'monitoring agent pods (pod, ready, status, restarts):'
k3s kubectl get pods -n kube-system --no-headers 2>/dev/null |
  awk '$1 ~ /^ama-/ { print $1, $2, $3, $4 }' | mask | head -n 6
echo 'warning events (count, namespace, object, reason):'
k3s kubectl get events -A --field-selector type=Warning \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.involvedObject.kind}{"/"}{.involvedObject.name}{" "}{.reason}{"\n"}{end}' 2>/dev/null |
  grep -Ev ' (HealthCheckFailed|FailedGetResourceMetric|FailedComputeMetricsReplicas)$' |
  mask | sort | uniq -c | sort -rn | head -n 12
