#!/usr/bin/env bash
# Runs on a site node through Run Command when a site deployment fails. For the Flux OCI
# sources that failed signature verification, prints the source-controller version, the
# format of each verification key, and whether the registry holds a classic cosign
# signature and Sigstore bundles for the verified digest. Keys, tokens and credentials are
# never printed; registry requests pass them to curl on standard input.
set -u
k3s kubectl get ocirepositories.source.toolkit.fluxcd.io -A -o json 2>/dev/null |
  python3 -c '
import base64
import ipaddress
import json
import re
import subprocess
import sys


def run(arguments, standard_input=None):
    try:
        result = subprocess.run(
            arguments, input=standard_input, capture_output=True, text=True, timeout=40
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def kubectl_json(*arguments):
    try:
        return json.loads(run(["k3s", "kubectl", *arguments, "-o", "json"]) or "{}")
    except ValueError:
        return {}


def key_format(value):
    try:
        raw = base64.b64decode(value, validate=True).strip()
    except ValueError:
        return "unreadable"
    if raw.startswith(b"-----BEGIN PUBLIC KEY-----"):
        return "pem"
    try:
        inner = base64.b64decode(raw, validate=True).strip()
    except ValueError:
        return "other"
    return "base64-encoded-pem" if inner.startswith(b"-----BEGIN") else "other"


def quoted(text):
    return "\"" + text.replace("\\", "\\\\").replace("\"", "\\\"") + "\""


def curl(config, url, *options):
    return run(["curl", "--silent", "--max-time", "15", "--config", "-", *options, url], config)


def address_class(text):
    try:
        return "private" if ipaddress.ip_address(text.strip()).is_private else "public"
    except ValueError:
        return "unknown"


def answer(text):
    body, _, tail = (text or "").rpartition("\n")
    return body, tail


def registry_state(host, repository, digest, auth):
    try:
        user = base64.b64decode(auth, validate=True).decode()
    except ValueError:
        return "credentials unreadable"
    token_url = "https://{0}/oauth2/token?service={0}&scope=repository:{1}:pull".format(
        host, repository
    )
    body, tail = answer(
        curl(
            "user = " + quoted(user) + "\n",
            token_url,
            "--write-out",
            "\\n%{http_code} %{remote_ip}",
        )
    )
    code, _, address = tail.partition(" ")
    state = "registry address {} token={}".format(address_class(address), code or "000")
    try:
        token = json.loads(body)["access_token"]
    except (ValueError, KeyError, TypeError):
        return state
    bearer = "header = " + quoted("Authorization: Bearer " + token) + "\n"
    manifest = "header = " + quoted(
        "Accept: application/vnd.oci.image.manifest.v1+json, "
        "application/vnd.docker.distribution.manifest.v2+json"
    ) + "\n"
    index = "header = " + quoted("Accept: application/vnd.oci.image.index.v1+json") + "\n"
    base = "https://{}/v2/{}".format(host, repository)
    body, classic = answer(
        curl(
            bearer + manifest,
            "{}/manifests/sha256-{}.sig".format(base, digest.split(":", 1)[1]),
            "--write-out",
            "\\n%{http_code}",
        )
    )
    payload = "none"
    if classic == "200":
        try:
            layer = json.loads(body)["layers"][0]["digest"]
            payload = curl(
                bearer,
                "{}/blobs/{}".format(base, layer),
                "--location",
                "--output",
                "/dev/null",
                "--write-out",
                "%{http_code}",
            ) or "000"
        except (ValueError, KeyError, IndexError, TypeError):
            payload = "unreadable"
    body, code = answer(
        curl(bearer + index, "{}/referrers/{}".format(base, digest), "--write-out", "\\n%{http_code}")
    )
    try:
        manifests = json.loads(body)["manifests"] if code == "200" else None
        types = sorted({str(item.get("artifactType") or "none") for item in manifests})
        referrers = "referrers={} types={}".format(len(manifests), ",".join(types)[:160])
    except (ValueError, KeyError, AttributeError, TypeError):
        referrers = "referrers={}".format(code or "000")
    return "{} classic signature={} payload={} {}".format(
        state, classic or "000", payload, referrers
    )


try:
    sources = json.loads(sys.stdin.read() or "{}").get("items", [])
except ValueError:
    sources = []
failed = []
for source in sources:
    conditions = (source.get("status") or {}).get("conditions") or []
    ready = next((c for c in conditions if c.get("type") == "Ready"), {})
    if ready.get("reason") == "VerificationError":
        failed.append(source)
if not failed:
    print("no source failed signature verification")
    sys.exit(0)
controller = kubectl_json("get", "deployment", "source-controller", "-n", "flux-system")
pod = ((controller.get("spec") or {}).get("template") or {}).get("spec") or {}
images = [str(container.get("image") or "") for container in pod.get("containers") or []]
print("source-controller " + (images[0].rsplit(":", 1)[-1][:40] if images else "unknown"))
formats = {}
checked = {}
for source in failed:
    metadata, spec = source.get("metadata") or {}, source.get("spec") or {}
    namespace = metadata.get("namespace", "")
    secret = kubectl_json(
        "get", "secret", ((spec.get("verify") or {}).get("secretRef") or {}).get("name", "-"),
        "-n", namespace,
    )
    keys = {k: v for k, v in (secret.get("data") or {}).items() if k.endswith(".pub")}
    for name, value in keys.items() or [("none", "")]:
        label = "{} {}".format(name, key_format(value) if value else "missing")
        formats[label] = formats.get(label, 0) + 1
    match = re.fullmatch(r"oci://([^/]+)/(.+)", str(spec.get("url") or ""))
    digest = str((spec.get("ref") or {}).get("digest") or "")
    if not match or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        continue
    host, repository = match.groups()
    target = "{}@{}".format(repository, digest[:19])
    if target in checked:
        continue
    pull = kubectl_json(
        "get", "secret", (spec.get("secretRef") or {}).get("name", "-"), "-n", namespace
    )
    try:
        config = json.loads(base64.b64decode(pull["data"][".dockerconfigjson"]))
        auth = config["auths"][host]["auth"]
    except (KeyError, TypeError, ValueError):
        checked[target] = "pull credentials unavailable"
        continue
    checked[target] = registry_state(host, repository, digest, auth)
for label, count in sorted(formats.items()):
    print("verification key {} in {} source(s)".format(label, count))
for target, state in sorted(checked.items()):
    print("{} {}".format(target, state)[:300])
'
