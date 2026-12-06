#!/usr/bin/env bash
# Runs on a cloud site node through Run Command. Prints the newest inbox entries, decision log
# records and workflow cases of the site database as message types, statuses, event types,
# outcome codes and times, the senders of the newest candidate events and the permitted
# reporters of the sample records, which are partner partition names. Any value in another
# form, such as message content, is withheld, and the SQL administrator password stays inside
# the SQL Server container.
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
