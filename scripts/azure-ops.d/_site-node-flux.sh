#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints the Flux
# sources, Helm releases and kustomizations that are not ready, one line each, with the
# reason and the shortened Ready message, with identifiers, addresses, tokens and long
# encoded values masked. Run Command returns at most 4,096 bytes of output, so the list
# is limited.
set -u
for kind in ocirepositories.source.toolkit.fluxcd.io helmreleases.helm.toolkit.fluxcd.io \
  kustomizations.kustomize.toolkit.fluxcd.io; do
  k3s kubectl get "$kind" -A -o json 2>/dev/null || echo '{"items": []}'
  printf '\n---\n'
done | python3 -c '
import json
import re
import sys

MASKS = [
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}"), "<token>"),
    (re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"([0-9]{1,3}\.){3}[0-9]{1,3}"), "<ip>"),
    (re.compile(r"[A-Za-z0-9+/=_-]{48,}"), "<data>"),
]


def mask(text):
    text = " ".join(str(text).split())
    for pattern, replacement in MASKS:
        text = pattern.sub(replacement, text)
    return text


items = []
for document in sys.stdin.read().split("\n---\n"):
    try:
        items.extend(json.loads(document).get("items", []))
    except ValueError:
        continue
shown = 0
for item in items:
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
    print(line[:260])
    shown += 1
    if shown == 14:
        break
if shown == 0:
    print("every Flux object is ready")
'
