#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment or a Tier A test fails. Prints
# the Kubernetes state of the Container insights agent in every namespace: its daemon sets and
# deployments with desired and ready counts, its pods, the Helm release of the Azure Monitor
# extension with status and revision (from the release labels, without reading the release),
# whether the agent's configuration map exists, the Warning event reasons of its objects, the
# last termination of each agent container with its termination message, the messages of failed
# agent probes (fixed texts of the agent's probe scripts, masked), the CPU and memory use of the
# nodes and of the busiest pods, the newest revision and its age of every Helm release of the
# cluster, the operating system and architecture labels of the nodes that its node
# affinity selects on, and the Arc agents that install and authenticate extensions. No log line or
# configuration value is printed. Run Command returns at most 4,096 bytes of output, so every list
# is limited.
set -u
mask() {
  sed -u -E \
    -e 's/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/<id>/g' \
    -e 's/([0-9]{1,3}\.){3}[0-9]{1,3}/<ip>/g' \
    -e 's/-[a-z0-9]{8,10}-[a-z0-9]{5}( |$)/-<pod>\1/g' |
    stdbuf -oL cut -c1-160
}
echo 'monitoring agent workloads (namespace, kind/name, desired, ready):'
{
  k3s kubectl get daemonsets -A \
    -o jsonpath='{range .items[*]}{.metadata.namespace}{" DaemonSet/"}{.metadata.name}{" "}{.status.desiredNumberScheduled}{" "}{.status.numberReady}{"\n"}{end}' 2>/dev/null
  k3s kubectl get deployments -A \
    -o jsonpath='{range .items[*]}{.metadata.namespace}{" Deployment/"}{.metadata.name}{" "}{.spec.replicas}{" "}{.status.readyReplicas}{"\n"}{end}' 2>/dev/null
} | awk '$2 ~ /^(DaemonSet|Deployment)\/ama-/' | mask | head -n 8
echo 'monitoring agent pods (namespace, pod, ready, status, restarts):'
k3s kubectl get pods -A --no-headers 2>/dev/null |
  awk '$2 ~ /^ama-/ { print $1, $2, $3, $4, $5 }' | mask | head -n 8
echo 'monitoring extension releases (namespace, release, status, revision):'
k3s kubectl get secrets -A -l owner=helm \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.labels.name}{" "}{.metadata.labels.status}{" "}{.metadata.labels.version}{"\n"}{end}' 2>/dev/null |
  awk '$2 ~ /azuremonitor/' | mask | sort -k4,4n | tail -n 4
echo 'monitoring agent configuration map:'
if [ -n "$(k3s kubectl get configmap container-azm-ms-agentconfig -n kube-system \
  --ignore-not-found -o name 2>/dev/null)" ]; then
  echo 'present'
else
  echo 'absent'
fi
echo 'monitoring agent warning events (count, namespace, object, reason):'
k3s kubectl get events -A --field-selector type=Warning \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.involvedObject.kind}{"/"}{.involvedObject.name}{" "}{.reason}{"\n"}{end}' 2>/dev/null |
  awk '$2 ~ /\/(ama-|azuremonitor)/' | mask | sort | uniq -c | sort -rn | head -n 6
echo 'monitoring agent last terminations (container, reason, exit code, finished):'
k3s kubectl get pods -n kube-system \
  -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.image}{" "}{.name}{" "}{.lastState.terminated.reason}{" "}{.lastState.terminated.exitCode}{" "}{.lastState.terminated.finishedAt}{"\n"}{end}{end}' 2>/dev/null |
  awk '$1 ~ /containerinsights|ciprod/ && NF >= 5 { $1 = ""; sub(/^ /, ""); print }' |
  mask | head -n 6
echo 'monitoring agent termination messages (count, container, message):'
k3s kubectl get pods -n kube-system \
  -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.image}{"\t"}{.name}{"\t"}{.lastState.terminated.message}{"\n"}{end}{end}' 2>/dev/null |
  awk -F '\t' '$1 ~ /containerinsights|ciprod/ && $3 != "" { gsub(/[\r\n]+/, " ", $3); print $2, $3 }' |
  sed -u -E -e 's/[A-Za-z0-9+\/=_-]{32,}/<value>/g' | mask | sort | uniq -c | head -n 4
echo 'node usage (cpu, cpu percent, memory, memory percent):'
k3s kubectl top node --no-headers 2>/dev/null | awk '{ print $2, $3, $4, $5 }' | head -n 3
echo 'pods with the highest CPU use (namespace, pod, cpu, memory):'
k3s kubectl top pods -A --no-headers --sort-by=cpu 2>/dev/null | mask | head -n 6
echo 'monitoring agent probe messages (count, message):'
k3s kubectl get events -n kube-system --field-selector type=Warning,reason=Unhealthy \
  -o jsonpath='{range .items[*]}{.involvedObject.name}{" "}{.message}{"\n"}{end}' 2>/dev/null |
  awk '$1 ~ /^ama-/ { $1 = ""; sub(/^ /, ""); print }' |
  sed -u -E -e 's/[A-Za-z0-9+\/=_-]{32,}/<value>/g' | mask | sort | uniq -c | sort -rn | head -n 4
echo 'Helm releases (namespace, release, newest revision, status, minutes since):'
now="$(date -u +%s)"
k3s kubectl get secrets -A -l owner=helm \
  -o jsonpath='{range .items[*]}{.metadata.namespace}{" "}{.metadata.labels.name}{" "}{.metadata.labels.version}{" "}{.metadata.labels.status}{" "}{.metadata.creationTimestamp}{"\n"}{end}' 2>/dev/null |
  sort -k1,1 -k2,2 -k3,3n |
  awk -v now="$now" '
    { key = $1 " " $2; line[key] = $1 " " $2 " " $3 " " $4; stamp[key] = $5 }
    END {
      for (key in line) {
        cmd = "date -u -d " stamp[key] " +%s"; cmd | getline then; close(cmd)
        printf "%s %d\n", line[key], (now - then) / 60
      }
    }' | sort | mask | head -n 10
echo 'nodes (os, architecture, type label):'
k3s kubectl get nodes \
  -o jsonpath='{range .items[*]}{.metadata.labels.kubernetes\.io/os}{" "}{.metadata.labels.kubernetes\.io/arch}{" "}{.metadata.labels.type}{"\n"}{end}' 2>/dev/null |
  sort | uniq -c | head -n 4
echo 'Arc extension agents (pod, ready, status, restarts):'
k3s kubectl get pods -n azure-arc --no-headers 2>/dev/null |
  awk '$1 ~ /^(extension-manager|clusteridentityoperator|config-agent)-/ { print $1, $2, $3, $4 }' |
  mask | head -n 4
