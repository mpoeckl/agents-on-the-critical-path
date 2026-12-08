#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. Prints certificates,
# workloads and containers that are not ready, unbound claims and incomplete jobs, then
# selected Warning events, in namespaces with
# Flux Kustomizations except flux-system, and cert-manager. Messages are masked and shortened and
# output stays below the 4,096-byte Run Command limit.
set -u
for kind in certificates.cert-manager.io certificaterequests.cert-manager.io \
  issuers.cert-manager.io clusterissuers.cert-manager.io deployments.apps statefulsets.apps \
  pods persistentvolumeclaims jobs.batch events kustomizations.kustomize.toolkit.fluxcd.io \
  storageclasses.storage.k8s.io cronjobs.batch; do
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


documents = []
for document in sys.stdin.read().split("\n---\n"):
    try:
        documents.append(json.loads(document).get("items", []))
    except ValueError:
        continue
namespaces = {"cert-manager"} | {
    item.get("metadata", {}).get("namespace")
    for items in documents for item in items if item.get("kind") == "Kustomization"
} - {None, "", "flux-system"}
binding_modes = {
    item.get("metadata", {}).get("name"): item.get("volumeBindingMode", "Unknown")
    for items in documents for item in items if item.get("kind") == "StorageClass"
}
consumers = {}
for items in documents:
    for item in items:
        kind = item.get("kind")
        metadata = item.get("metadata", {})
        if kind == "Pod":
            spec = item.get("spec", {})
        elif kind == "CronJob":
            spec = item.get("spec", {}).get("jobTemplate", {}).get("spec", {}).get(
                "template", {}
            ).get("spec", {})
        else:
            continue
        for volume in spec.get("volumes", []):
            claim = volume.get("persistentVolumeClaim", {}).get("claimName")
            if claim:
                key = (metadata.get("namespace", ""), claim)
                consumers.setdefault(key, set()).add("{}/{}/{}".format(
                    kind, metadata.get("namespace", ""), metadata.get("name", "")
                ))
lines = []
for items in documents:
    for item in items:
        kind = item.get("kind", "")
        metadata = item.get("metadata", {})
        namespace = metadata.get("namespace", "")
        if namespace not in namespaces and kind != "ClusterIssuer":
            continue
        prefix = "{}/{}{}".format(
            kind, namespace + "/" if namespace else "", metadata.get("name", "")
        )
        status = item.get("status", {})
        conditions = {c.get("type"): c for c in status.get("conditions", [])}
        if kind in {"Certificate", "CertificateRequest", "Issuer", "ClusterIssuer"}:
            ready = conditions.get("Ready", {})
            if ready.get("status") == "True":
                continue
            line = "{} ready={} reason={} message={}".format(
                prefix, ready.get("status", "Unknown"), ready.get("reason", ""),
                mask(ready.get("message", ""))[:240],
            )
            if kind == "Certificate":
                line += " issuing={} failedIssuanceAttempts={} lastFailureTime={}".format(
                    conditions.get("Issuing", {}).get("reason", ""),
                    status.get("failedIssuanceAttempts", 0), status.get("lastFailureTime", ""),
                )
            lines.append(line)
        elif kind in {"Deployment", "StatefulSet"}:
            desired = item.get("spec", {}).get("replicas", 1)
            updated, ready, available = (
                status.get(field, 0)
                for field in ("updatedReplicas", "readyReplicas", "availableReplicas")
            )
            if (
                all(count >= desired for count in (updated, ready, available))
                and status.get("observedGeneration", 0) >= metadata.get("generation", 0)
            ):
                continue
            lines.append(
                "{} desired={} updated={} ready={} available={} observedGeneration={} "
                "generation={} progressing={}".format(
                    prefix, desired, updated, ready, available,
                    status.get("observedGeneration", 0), metadata.get("generation", 0),
                    conditions.get("Progressing", {}).get("reason", ""),
                )
            )
        elif kind == "Pod":
            if status.get("phase") == "Succeeded":
                continue
            for container_kind, spec_key, status_key in (
                ("init", "initContainers", "initContainerStatuses"),
                ("main", "containers", "containerStatuses"),
            ):
                containers = {c["name"]: c for c in status.get(status_key, [])}
                names = dict.fromkeys(
                    [c["name"] for c in item.get("spec", {}).get(spec_key, [])]
                    + list(containers)
                )
                for name in names:
                    container = containers.get(name, {})
                    state = container.get("state", {})
                    waiting = state.get("waiting")
                    if waiting is None and (
                        container.get("ready") is True
                        or (container_kind == "init"
                            and state.get("terminated", {}).get("exitCode") == 0)
                    ):
                        continue
                    lines.append("{} container={} kind={} ready={} waiting={}".format(
                        prefix, name, container_kind, container.get("ready", False),
                        (waiting or {}).get("reason", "Unknown" if not container else ""),
                    ))
        elif kind == "PersistentVolumeClaim":
            if status.get("phase") == "Bound":
                continue
            storage_class = item.get("spec", {}).get("storageClassName", "")
            lines.append(
                "{} phase={} storageClass={} volumeBindingMode={} consumers {}".format(
                    prefix, status.get("phase", "Unknown"), storage_class or "<none>",
                    binding_modes.get(storage_class, "Unknown"),
                    ",".join(sorted(consumers.get((namespace, metadata.get("name")), set())))
                    or "<none>",
                )
            )
        elif kind == "Job":
            if conditions.get("Complete", {}).get("status") == "True":
                continue
            failed = conditions.get("Failed", {})
            lines.append("{} active={} failed={} reason={}".format(
                prefix, status.get("active", 0), status.get("failed", 0),
                failed.get("reason", "") if failed.get("status") == "True" else "",
            ))
        elif kind == "Event":
            reason = item.get("reason", "")
            if item.get("type") != "Warning" or reason not in {
                "FailedMount", "FailedCreate", "FailedScheduling", "FailedAttachVolume", "BackOff"
            }:
                continue
            involved = item.get("involvedObject", {})
            lines.append("Warning count={} object {}/{}/{} reason={}".format(
                item.get("series", {}).get("count", item.get("count", 1)),
                involved.get("kind", ""), namespace, involved.get("name", ""), reason,
            ))

size = 0
for line in lines:
    line = mask(line).encode()[:650].decode("utf-8", errors="ignore")
    length = len(line.encode()) + 1
    if size + length > 3900:
        break
    print(line)
    size += length
'
