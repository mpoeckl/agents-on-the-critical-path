#!/usr/bin/env bash
# Usage: ./deploy.sh site-flow-state <run>
# Prints the newest inbox entries, decision log records and workflow cases of a cloud site's
# database as codes and times only, to locate where a message flow stopped on the site, and the
# events and failure lines of the decision service as kinds and counts.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

flow_state_rows() {
  local section="$1"
  awk -F '\t' -v section="$section" '$1 == section' | cut -f2-
}

main() {
  if [ "$#" -ne 1 ] || ! cp_run_id_ok "$1"; then
    echo "Usage: ./deploy.sh site-flow-state <run>"
    return 1
  fi
  cp_init || return 1
  cp_deadline 15 || return 1
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_RUN_ID
  local state output
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The site stack must have succeeded."
    return 1
  }
  site_load_stack_settings || return 1
  output="$(site_node_script "$(site_node_name)" \
    "$(dirname "${BASH_SOURCE[0]}")/../tier-a/site_flow_state.sh")" || {
    echo "The site node did not answer."
    return 1
  }
  flow_state_rows error <<<"$output" | sed 's/^/Site database: /'
  cp_section "Inbox entries"
  flow_state_rows inbox <<<"$output" |
    cp_table "Received (UTC)" "Message type" "Status" "Attempts" "Data class"
  cp_section "Decision log records"
  flow_state_rows audit <<<"$output" | cp_table "Recorded (UTC)" "Event type" "Outcome"
  cp_section "Workflow cases"
  flow_state_rows cases <<<"$output" | cp_table "Created (UTC)" "Workflow"
  cp_section "Candidate event senders"
  flow_state_rows senders <<<"$output" | cp_table "Received (UTC)" "Sender"
  cp_section "Sample records"
  flow_state_rows records <<<"$output" | cp_table "Record" "Version" "Permitted reporters"
  cp_section "Decision service events"
  flow_state_rows events <<<"$output" |
    cp_table "Last seen (UTC)" "Object" "Reason" "Count" "Probe" "Failure"
  cp_section "Decision service revisions"
  flow_state_rows replicasets <<<"$output" | cp_table "Created (UTC)" "Revision" "Replicas"
  cp_section "Pod template fields changed by the newest revision"
  flow_state_rows template <<<"$output" | cp_table "Field"
  cp_section "Decision service pods"
  flow_state_rows pods <<<"$output" | cp_table "Created (UTC)" "Container started (UTC)" "Restarts"
  cp_section "Decision service failure lines"
  flow_state_rows service <<<"$output" | cp_table "Count" "Line"
}

main "$@" 2>&1 | cp_sanitise
