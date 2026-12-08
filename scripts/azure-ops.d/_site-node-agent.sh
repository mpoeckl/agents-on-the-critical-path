#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment or a Tier A test fails. Prints
# why processes of the Container insights agent stop: the kernel's out-of-memory messages, the
# memory limits of the agent containers, and the warning and error lines of the agent's own log
# files inside each agent pod (Fluent Bit, its output plugin and the monitoring agent), masked and
# shortened. Run Command returns at most 4,096 bytes of output, so every list is limited.
set -u
mask() {
  sed -u -E \
    -e 's/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/<id>/g' \
    -e 's/([0-9]{1,3}\.){3}[0-9]{1,3}/<ip>/g' \
    -e 's/[A-Za-z0-9+\/=_-]{32,}/<value>/g' \
    -e 's/-[a-z0-9]{8,10}-[a-z0-9]{5}( |$)/-<pod>\1/g' |
    stdbuf -oL cut -c1-160
}
echo 'kernel out-of-memory messages (newest):'
dmesg 2>/dev/null | grep -iE 'out of memory|oom-kill|killed process' | tail -n 3 |
  sed -u -E 's/^\[[ 0-9.]+\] //' | mask
echo 'agent container memory limits (pod, container, limit):'
k3s kubectl get pods -n kube-system \
  -o jsonpath='{range .items[*]}{range .spec.containers[*]}{.image}{" "}{.name}{" "}{.resources.limits.memory}{"\n"}{end}{end}' 2>/dev/null |
  awk '$1 ~ /containerinsights|ciprod/ { print $2, $3 }' | sort -u | head -n 4
pods="$(k3s kubectl get pods -n kube-system --no-headers -o custom-columns=NAME:.metadata.name 2>/dev/null |
  grep -E '^ama-logs(-rs)?-' | head -n 2)"
for pod in $pods; do
  printf 'agent log lines of %s:\n' "$(printf '%s' "$pod" | sed -E 's/-[a-z0-9]{8,10}-[a-z0-9]{5}$/-<pod>/; s/-[a-z0-9]{5}$/-<pod>/')"
  k3s kubectl exec -n kube-system "$pod" -c ama-logs -- sh -c '
    for file in /var/opt/microsoft/docker-cimprov/log/fluent-bit.log \
      /var/opt/microsoft/docker-cimprov/log/fluent-bit-out-oms-runtime.log \
      /var/opt/microsoft/linuxmonagent/log/mdsd.err; do
      [ -r "$file" ] || continue
      tail -n 400 "$file" | grep -iE "error|fatal|panic|segv|signal|exit|fail" | tail -n 3 |
        sed -u "s|^|${file##*/}: |"
    done' 2>/dev/null | mask | head -n 9
done
