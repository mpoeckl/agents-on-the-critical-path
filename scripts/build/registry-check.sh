#!/usr/bin/env bash
# Check registry private connectivity using the build identity.
set -euo pipefail

python3 - "$@" <<'PY'
import base64
import email.parser
import ipaddress
import json
import re
import subprocess
import sys
import urllib.parse
import uuid


def main():
    login, data, prefix, client = sys.argv[1:]
    if not re.fullmatch(r"[a-z0-9]+\.azurecr\.io", login):
        raise ValueError()
    if not re.fullmatch(r"[a-z0-9]+\.[a-z0-9]+\.data\.azurecr\.io", data):
        raise ValueError()
    uuid.UUID(client)
    network = ipaddress.ip_network(prefix, strict=True)
    for label, host in (("login-server", login), ("data-endpoint", data)):
        result = subprocess.run(
            ["getent", "ahosts", host], capture_output=True, text=True, check=True, timeout=15
        )
        addresses = {line.split()[0] for line in result.stdout.splitlines() if line.split()}
        if not addresses or any(ipaddress.ip_address(address) not in network for address in addresses):
            raise ValueError()
        print(f"resolve-{label} private", flush=True)

    def request(url, data=None, headers=None):
        def quote(value):
            if "\n" in value or "\r" in value:
                raise ValueError()
            return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

        config = ["url = " + quote(url)]
        for key, value in (headers or {}).items():
            config.append("header = " + quote(key + ": " + value))
        if data is not None:
            config.append("data = " + quote(data))
        response = subprocess.run(
            ["curl", "--disable", "--config", "-", "--silent", "--show-error", "--include",
             "--max-time", "20", "--noproxy", "*", "--proto", "=http,https",
             "--max-redirs", "0", "--write-out", "\n%{http_code}\n"],
            input="\n".join(config) + "\n", capture_output=True, text=True, check=True, timeout=25,
        ).stdout
        raw, code, tail = response.rsplit("\n", 2)
        if tail or code != "200" or len(raw) > 1024 * 1024:
            raise ValueError()
        head, body = raw.split("\n\n", 1)
        lines = head.splitlines()
        if not re.fullmatch(r"HTTP/\S+ 200(?: .*)?", lines[0]):
            raise ValueError()
        parsed = email.parser.Parser().parsestr("\n".join(lines[1:]) + "\n\n")
        return json.loads(body), parsed.get("Link")

    query = urllib.parse.urlencode({
        "api-version": "2018-02-01",
        "resource": "https://containerregistry.azure.net",
        "client_id": client,
    })
    identity, _ = request(
        "http://169.254.169.254/metadata/identity/oauth2/token?" + query,
        headers={"Metadata": "true"},
    )
    token = identity["access_token"]
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError()
    claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    tenant = str(uuid.UUID(claims["tid"]))

    def post(path, values):
        body = urllib.parse.urlencode(values)
        return request("https://" + login + path, data=body)[0]

    refresh = post("/oauth2/exchange", {
        "grant_type": "access_token", "service": login, "tenant": tenant, "access_token": token
    })["refresh_token"]
    access = post("/oauth2/token", {
        "grant_type": "refresh_token", "service": login,
        "scope": "registry:catalog:*", "refresh_token": refresh
    })["access_token"]
    if not isinstance(access, str) or not access:
        raise ValueError()
    print("authenticate ok", flush=True)

    url = "https://" + login + "/v2/_catalog?n=100"
    seen = set()
    count = 0
    while url:
        if url in seen or len(seen) >= 10000:
            raise ValueError()
        seen.add(url)
        catalogue, link = request(url, headers={"Authorization": "Bearer " + access})
        repositories = catalogue["repositories"]
        if not isinstance(repositories, list) or not all(isinstance(item, str) for item in repositories):
            raise ValueError()
        count += len(repositories)
        if not link:
            break
        match = re.fullmatch(r'\s*<([^>]+)>\s*;\s*rel="?next"?\s*', link)
        if not match:
            raise ValueError()
        url = urllib.parse.urljoin(url, match.group(1))
        target = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(target.query, strict_parsing=True)
        if (target.scheme != "https" or target.netloc != login or target.path != "/v2/_catalog"
                or target.fragment or set(query) != {"n", "last"}
                or query["n"] != ["100"] or len(query["last"]) != 1):
            raise ValueError()
    print(f"catalogue {count} repositories", flush=True)


try:
    main()
except Exception:
    sys.exit(1)
PY
