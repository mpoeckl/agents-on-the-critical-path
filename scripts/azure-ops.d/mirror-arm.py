#!/usr/bin/env python3
"""Start and observe registry imports without exposing ARM credentials."""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

MANAGEMENT = "management.azure.com"
TRANSIENT = {
    "toomanyrequests": "TooManyRequests",
    "throttled": "TooManyRequests",
    "throttling": "TooManyRequests",
    "internalservererror": "InternalServerError",
    "serviceunavailable": "ServiceUnavailable",
    "badgateway": "BadGateway",
    "gatewaytimeout": "GatewayTimeout",
}
PERMANENT = {
    "unauthorized": "Unauthorized",
    "forbidden": "Forbidden",
    "denied": "DENIED",
    "manifest_unknown": "MANIFEST_UNKNOWN",
    "authorizationfailed": "AuthorizationFailed",
    "validationfailed": "ValidationFailed",
    "badrequest": "BadRequest",
    "invalidinput": "InvalidInput",
    "invalidtemplate": "InvalidTemplate",
    "invalidresourcetype": "InvalidResourceType",
    "invalidparameter": "InvalidParameter",
    "quotaexceeded": "QuotaExceeded",
}


def sanitise(value: str, token: str = "") -> str:
    """Mask credentials and identifiers before displaying service text."""
    secrets = {
        secret
        for secret in (
            token,
            os.environ.get("CP_DOCKERHUB_USERNAME", ""),
            os.environ.get("CP_DOCKERHUB_TOKEN", ""),
        )
        if secret
    }
    if secrets:
        value = re.sub(
            "|".join(re.escape(secret) for secret in sorted(secrets, key=len, reverse=True)),
            lambda _: "<redacted>",
            value,
        )
    value = re.sub(r"(?i)\bbearer\s+\S+", "<redacted>", value)
    value = re.sub(
        r"(?i)(password|token|secret|authorization)\s*[:=]\s*\S+", r"\1=<redacted>", value
    )
    value = re.sub(r"https?://\S+", "<url>", value)
    value = re.sub(r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*", "<token>", value)
    value = re.sub(r"[A-Za-z0-9+/=_-]{40,}", "<redacted>", value)
    value = re.sub(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        "<id>",
        value,
    )
    value = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "<email>", value)
    value = re.sub(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", "<ip>", value)
    return re.sub(r"[\x00-\x1f\x7f]", " ", value)[:180]


def service_error(data: object, token: str) -> tuple[str, str]:
    """Select a nested service error and sanitise its code and message."""
    errors: list[dict[str, object]] = []

    def collect(item: object) -> None:
        if isinstance(item, dict):
            errors.append(item)
            for key in ("error", "details", "innererror", "innerError"):
                collect(item.get(key))
        elif isinstance(item, list):
            for child in item:
                collect(child)

    collect(data)
    for codes in (PERMANENT, TRANSIENT):
        for item in reversed(errors):
            raw_code = item.get("code")
            if isinstance(raw_code, str) and raw_code.lower() in codes:
                message = item.get("message", "")
                return codes[raw_code.lower()], sanitise(
                    message if isinstance(message, str) else "", token
                )
    for item in reversed(errors):
        raw_code = item.get("code")
        if isinstance(raw_code, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,49}", raw_code):
            message = item.get("message", "")
            return sanitise(raw_code, token), sanitise(
                message if isinstance(message, str) else "", token
            )
    return "", ""


def fail(code: str, message: str, *, retryable: bool = False) -> None:
    """Report only a recognised error code, never a service response body."""
    print(f"ERROR: ({code}) {message}", file=sys.stderr)
    raise SystemExit(10 if retryable else 1)


def operation_url(url: str, registry_id: str) -> str:
    """Accept only HTTPS ARM operation URLs in the registry subscription."""
    parts = urllib.parse.urlsplit(url)
    subscription = registry_id.split("/")[2]
    if (
        parts.scheme != "https"
        or parts.netloc.lower() != MANAGEMENT
        or parts.fragment
        or not parts.path.lower().startswith(f"/subscriptions/{subscription.lower()}/")
        or "%" in parts.path
        or any(part in (".", "..") for part in parts.path.split("/"))
        or any(ord(char) < 33 or ord(char) > 126 for char in url)
        or "\\" in url
    ):
        raise ValueError("Invalid operation URL")
    return url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        """Do not forward credentials to a redirect target."""
        return None


def main() -> None:
    """Call the ARM importImage API or read its long-running operation."""
    try:
        request_data = json.load(sys.stdin)
        registry_id = request_data["registry_id"]
        if not re.fullmatch(
            r"/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[A-Za-z0-9._()\-]+"
            r"/providers/Microsoft\.ContainerRegistry/registries/[a-zA-Z0-9]+",
            registry_id,
            re.IGNORECASE,
        ):
            raise ValueError("Invalid registry ID")
        start = request_data["action"] == "start"
        if start:
            url = f"https://{MANAGEMENT}{registry_id}/importImage?api-version=2023-07-01"
            source_registry, source_image = request_data["source"].split("/", 1)
            username = os.environ.get("CP_DOCKERHUB_USERNAME", "")
            password = os.environ.get("CP_DOCKERHUB_TOKEN", "")
            if bool(username) != bool(password):
                raise ValueError("Incomplete Docker Hub credentials")
            source: dict[str, str | dict[str, str]] = {
                "registryUri": source_registry,
                "sourceImage": source_image + "@" + request_data["digest"],
            }
            if source_registry == "docker.io" and username and password:
                source["credentials"] = {"username": username, "password": password}
            body = json.dumps(
                {
                    "source": source,
                    "untaggedTargetRepositories": [request_data["mirror"]],
                    "mode": "NoForce",
                }
            ).encode()
        else:
            url = operation_url(request_data["url"], registry_id)
            body = None
        token = subprocess.run(
            [  # noqa: S607
                "az",
                "account",
                "get-access-token",
                "--resource",
                "https://management.azure.com/",
                "--query",
                "accessToken",
                "-o",
                "tsv",
                "--only-show-errors",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if not token or "\n" in token or "\r" in token:
            raise ValueError("Invalid token")
        request = urllib.request.Request(  # noqa: S310
            url,
            data=body,
            method="POST" if start else "GET",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(request, timeout=30) as response:
                status = response.status
                headers = response.headers
                raw = response.read() if not start and status == 200 else b""
                result = json.loads(raw) if raw else {}
        except urllib.error.HTTPError as error:
            try:
                error_data = json.loads(error.read(65536))
            except (ValueError, OSError):
                error_data = {}
            service_code, message = service_error(error_data, token)
            if (
                start
                and error.code == 409
                and service_code.lower()
                in ("", "conflict", "hcrp409", "operationinprogress", "anotheroperationinprogress")
            ):
                print(json.dumps({"state": "conflict"}))
                return
            http_code = {
                401: "Unauthorized",
                403: "Forbidden",
                429: "TooManyRequests",
            }.get(error.code, "ServiceUnavailable" if error.code >= 500 else "ArmRequestFailed")
            code = (
                service_code
                if service_code.lower() in PERMANENT or http_code == "ArmRequestFailed"
                else http_code
            )
            code = code or http_code
            fail(
                sanitise(code, token),
                message or "Registry import request failed.",
                retryable=code.lower() in TRANSIENT,
            )
        if start:
            header = headers.get("Azure-AsyncOperation") or headers.get("Location")
            if header:
                print(
                    json.dumps(
                        {
                            "state": "running",
                            "url": operation_url(header, registry_id),
                            "kind": "async" if headers.get("Azure-AsyncOperation") else "location",
                        }
                    )
                )
            elif status == 200:
                print(json.dumps({"state": "succeeded"}))
            else:
                fail("InvalidOperationUrl", "Registry import returned no operation URL.")
        elif status == 202:
            print(json.dumps({"state": "running"}))
        else:
            state = result.get(
                "status", "Succeeded" if request_data["kind"] == "location" else None
            )
            if not isinstance(state, str):
                raise ValueError("Invalid operation status")
            state = state.lower()
            if state in ("running", "inprogress", "accepted", "creating"):
                print(json.dumps({"state": "running"}))
            elif state == "succeeded":
                print(json.dumps({"state": "succeeded"}))
            elif state in ("failed", "canceled", "cancelled"):
                code, message = service_error(result.get("error"), token)
                print(
                    json.dumps(
                        {
                            "state": "failed",
                            "code": sanitise(code or "ImportFailed", token),
                            "message": message,
                            "retryable": code.lower() in TRANSIENT,
                        }
                    )
                )
            else:
                raise ValueError("Invalid operation status")
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        fail("ConnectionReset", "Registry import request should be retried.")
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        subprocess.SubprocessError,
        OSError,
    ):
        fail("InvalidArmResponse", "Registry import request or response was invalid.")


if __name__ == "__main__":
    main()
