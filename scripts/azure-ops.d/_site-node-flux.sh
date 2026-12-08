#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints the Flux
# sources, Helm releases and kustomizations that are not ready, one line each, with the
# reason, shortened Ready message and newest Warning event of a kustomization, with
# identifiers, addresses, tokens and long
# encoded values masked. Objects that failed for their own reason come before those that
# wait for a dependency or a health check. Run Command returns at most 4,096 bytes of
# output, so the lines and the list are limited.
set -u
for kind in ocirepositories.source.toolkit.fluxcd.io helmreleases.helm.toolkit.fluxcd.io \
  kustomizations.kustomize.toolkit.fluxcd.io events; do
  k3s kubectl get "$kind" -A -o json 2>/dev/null || echo '{"items": []}'
  printf '\n---\n'
done | python3 -c '
import json
import re
import sys
from datetime import datetime

MASKS = [
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}"), "<token>"),
    (re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"([0-9]{1,3}\.){3}[0-9]{1,3}"), "<ip>"),
    (re.compile(r"[A-Za-z0-9+/=_-]{48,}"), "<data>"),
]


def mask(text):
    text = " ".join(str(text).split())
    for pattern, replacement in MASKS[:-1]:
        text = pattern.sub(replacement, text)
    return MASKS[-1][0].sub(mask_data, text)


def mask_data(match):
    value = match.group()
    if re.fullmatch(
        r"[A-Za-z]+/[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?/"
        r"[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?", value
    ) and not any(MASKS[-1][0].search(part) for part in value.split("/")):
        return value
    return "<data>"


items = []
for document in sys.stdin.read().split("\n---\n"):
    try:
        items.extend(json.loads(document).get("items", []))
    except ValueError:
        continue
WAITING = {"DependencyNotReady", "HealthCheckFailed", "Progressing"}
events = [item for item in items if item.get("kind") == "Event"
          and item.get("type") == "Warning"]
lines = []
for item in items:
    if item.get("kind") == "Event":
        continue
    conditions = item.get("status", {}).get("conditions", [])
    ready = next((c for c in conditions if c.get("type") == "Ready"), {})
    if ready.get("status") == "True":
        continue
    metadata = item.get("metadata", {})
    line = "{} {}/{} ready={} reason={} message={}".format(
        metadata.get("namespace", ""),
        item.get("kind", ""),
        metadata.get("name", ""),
        ready.get("status", "Unknown"),
        ready.get("reason", ""),
        mask(ready.get("message", "")),
    )
    group = [line.encode()[:600].decode("utf-8", errors="ignore")]
    if item.get("kind") == "Kustomization":
        matching = [
            event for event in events
            if event.get("metadata", {}).get("namespace") == metadata.get("namespace")
            and event.get("involvedObject", {}).get("kind") == "Kustomization"
            and event.get("involvedObject", {}).get("name") == metadata.get("name")
            and (not metadata.get("uid")
                 or event.get("involvedObject", {}).get("uid") == metadata["uid"])
        ]
        if matching:
            newest = max(matching, key=lambda event: datetime.fromisoformat(
                event.get("series", {}).get("lastObservedTime")
                or event.get("lastTimestamp") or event.get("eventTime")
                or event.get("metadata", {}).get("creationTimestamp")
                or "1970-01-01T00:00:00Z"
            ).timestamp())
            group.append(("  event " + mask("{}: {}".format(
                newest.get("reason", ""), newest.get("message", "")
            ))).encode()[:600].decode("utf-8", errors="ignore"))
    lines.append((ready.get("reason", "") in WAITING, "\n".join(group)))
if not lines:
    print("every Flux object is ready")
size = 0
for _, line in sorted(lines, key=lambda entry: entry[0])[:14]:
    size += len(line.encode()) + 1
    if size > 3900:
        break
    print(line)
'
