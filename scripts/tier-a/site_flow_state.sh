#!/usr/bin/env bash
# Runs on a cloud site node through Run Command. Prints the newest inbox entries, decision log
# records and workflow cases of the site database as message types, statuses, event types,
# outcome codes and times, the senders of the newest candidate events and the permitted
# reporters of the sample records, which are partner partition names. It also prints the newest
# events of the decision service namespace as object kind and reason, with probe failures as
# probe and failure kind but never the event message, and the counts of the service's own failure
# lines, which name only a check or an error type. Any value
# in another form, such as message content, is withheld, and the SQL administrator password stays
# inside the SQL Server container.
set -uo pipefail

export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

pod="$(k3s kubectl -n local-data get pods -l app.kubernetes.io/name=sql \
  -o jsonpath='{.items[0].metadata.name}' 2>/dev/null)"
if [ -z "$pod" ]; then
  printf 'error\tsql-pod-missing\n'
  exit 0
fi

# Prints the rows of a query as the section name followed by tab-separated values.
run_query() {
  local section="$1" sql="$2" rows
  # The single-quoted script runs inside the SQL Server container, where the password variable
  # is set.
  # shellcheck disable=SC2016
  rows="$(printf 'SET NOCOUNT ON;\n%s\nGO\n' "$sql" |
    k3s kubectl -n local-data exec -i "$pod" -c sql -- /bin/bash -c '
      tool=/opt/mssql-tools18/bin/sqlcmd
      [ -x "$tool" ] || tool=/opt/mssql-tools/bin/sqlcmd
      if [ ! -x "$tool" ]; then
        echo "error|sqlcmd-missing"
        exit 0
      fi
      SQLCMDPASSWORD="$MSSQL_SA_PASSWORD" "$tool" -S localhost -U sa -C -d critical_path \
        -h -1 -W -s "|" -b
    ' 2>/dev/null)" || {
    printf 'error\t%s-query-failed\n' "$section"
    return 0
  }
  printf '%s\n' "$rows" | awk -F '|' -v section="$section" '
    NF == 0 { next }
    $1 == "error" { print "error\t" $2; next }
    {
      out = section
      for (i = 1; i <= NF; i++) {
        value = $i
        if (length(value) > 60 || value ~ /[^A-Za-z0-9 ._:\/,-]/) value = "(withheld)"
        out = out "\t" value
      }
      print out
    }'
}

run_query inbox "SELECT TOP 8 CONVERT(varchar(19), received_at, 126), message_type, status,
  attempts, data_class FROM ops.inbox_entry ORDER BY received_at DESC;"
run_query audit "SELECT TOP 16 LEFT(recorded_at, 19), event_type, LEFT(outcome, 60)
  FROM log.audit_record ORDER BY record_sequence DESC;"
run_query cases "SELECT TOP 5 CONVERT(varchar(19), created_at, 126), workflow
  FROM ops.workflow_case ORDER BY created_at DESC;"
run_query senders "SELECT TOP 3 CONVERT(varchar(19), received_at, 126), JSON_VALUE(message, '\$.data.sender')
  FROM ops.inbox_entry WHERE message_type LIKE N'%candidate-event%' ORDER BY received_at DESC;"
run_query records "SELECT object_id, version, (SELECT STRING_AGG(CONVERT(nvarchar(64), value), ',')
  FROM OPENJSON(fields, '\$.reporters')) FROM sample.record ORDER BY object_id;"

# Only the events of the service's Deployment, ReplicaSets and their pods; job pods are left out.
k3s kubectl -n decision-service get events --sort-by=.lastTimestamp \
  -o jsonpath='{range .items[*]}{.lastTimestamp}{"\t"}{.involvedObject.kind}{"\t"}{.reason}{"\t"}{.count}{"\t"}{.message}{"\t"}{.involvedObject.name}{"\n"}{end}' \
  </dev/null 2>/dev/null |
  awk -F '\t' '
    NF >= 6 && ($2 == "Deployment" || $2 == "ReplicaSet" ||
      ($2 == "Pod" && $6 ~ /^decision-service-[a-z0-9]+-[a-z0-9]+$/)) {
      probe = "-"
      if ($5 ~ /^Readiness probe/) probe = "readiness"
      else if ($5 ~ /^Liveness probe/) probe = "liveness"
      else if ($5 ~ /^Startup probe/) probe = "startup"
      kind = "-"
      if (probe != "-") {
        kind = "other"
        if ($5 ~ /deadline exceeded|Timeout/) kind = "timeout"
        else if ($5 ~ /connection refused/) kind = "connection-refused"
        else if (match($5, /statuscode: [0-9][0-9][0-9]/)) kind = "status-" substr($5, RSTART + 12, 3)
      }
      object = ($2 ~ /^[A-Za-z]+$/ && length($2) <= 40) ? $2 : "(withheld)"
      reason = ($3 ~ /^[A-Za-z]+$/ && length($3) <= 40) ? $3 : "(withheld)"
      count = ($4 ~ /^[0-9]+$/ && length($4) <= 6) ? $4 : "-"
      time = ($1 ~ /^[0-9T:-]+Z?$/) ? substr($1, 1, 19) : "-"
      print "events\t" time "\t" object "\t" reason "\t" count "\t" probe "\t" kind
    }' | tail -n 12
# The newest revisions of the service's ReplicaSets and the names of the pod template fields that
# differ between the newest two, so that a repeated rollout shows its cause; values are not printed.
k3s kubectl -n decision-service get replicasets -l app.kubernetes.io/name=decision-service \
  -o json </dev/null 2>/dev/null |
  python3 -c '
import json
import re
import sys

try:
    items = json.load(sys.stdin).get("items", [])
except (ValueError, AttributeError):
    raise SystemExit(0)


def revision(item):
    value = item.get("metadata", {}).get("annotations", {}).get("deployment.kubernetes.io/revision")
    return int(value) if isinstance(value, str) and value.isdigit() else 0


def flat(value, prefix=""):
    fields = {}
    if isinstance(value, dict):
        for key, item in value.items():
            fields.update(flat(item, prefix + "." + key if prefix else key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            name = item.get("name") if isinstance(item, dict) else None
            label = name if isinstance(name, str) else str(index)
            fields.update(flat(item, prefix + "[" + label + "]"))
    else:
        fields[prefix] = value
    return fields


items = sorted((item for item in items if isinstance(item, dict)), key=revision)
for item in items[-4:]:
    created = str(item.get("metadata", {}).get("creationTimestamp", "-"))[:19]
    replicas = item.get("status", {}).get("replicas", 0)
    print("replicasets\t%s\t%d\t%s" % (created, revision(item), replicas))
if len(items) >= 2:
    older = flat(items[-2].get("spec", {}).get("template", {}))
    newer = flat(items[-1].get("spec", {}).get("template", {}))
    names = sorted(
        name for name in set(older) | set(newer)
        if older.get(name) != newer.get(name) and not name.endswith("pod-template-hash")
    )
    for name in names[:10]:
        if re.fullmatch(r"[A-Za-z0-9_./\[\]-]{1,160}", name):
            print("template\t" + name)
' 2>/dev/null
service_pod="$(k3s kubectl -n decision-service get pods -l app.kubernetes.io/name=decision-service \
  -o jsonpath='{.items[0].metadata.name}' </dev/null 2>/dev/null)"
k3s kubectl -n decision-service get pods -l app.kubernetes.io/name=decision-service \
  -o jsonpath='{range .items[*]}{.metadata.creationTimestamp}{"\t"}{.status.containerStatuses[0].state.running.startedAt}{"\t"}{.status.containerStatuses[0].restartCount}{"\n"}{end}' \
  </dev/null 2>/dev/null |
  awk -F '\t' '$1 ~ /^[0-9T:-]+Z?$/ {
    started = ($2 ~ /^[0-9T:-]+Z?$/) ? substr($2, 1, 19) : "-"
    restarts = ($3 ~ /^[0-9]+$/) ? $3 : "-"
    print "pods\t" substr($1, 1, 19) "\t" started "\t" restarts
  }'
if [ -n "$service_pod" ]; then
  k3s kubectl -n decision-service logs "$service_pod" -c decision-service --since=6h \
    </dev/null 2>/dev/null |
    grep -oE '(Readiness failed|Background operation failed|Configuration load failed): [A-Za-z0-9 ,=._-]+' |
    cut -c1-100 | sed -E 's/[[:space:]]+$//' | sort | uniq -c | sort -rn | head -n 8 |
    awk '{ count = $1; $1 = ""; sub(/^ /, ""); print "service\t" count "\t" $0 }'
fi
exit 0
