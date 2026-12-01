"""Audience-bound projected tokens and TokenReview transport under section 9.2."""

import os
from collections.abc import Generator, Mapping
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from critical_path.core.errors import ContentFreeError
from critical_path.security.service_tokens import ServiceTokenValidator

_SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
_DEFAULT_TOKEN_PATH = _SERVICE_ACCOUNT_DIR / "token"
_DEFAULT_CA_PATH = _SERVICE_ACCOUNT_DIR / "ca.crt"


def projected_token(path: str | Path) -> str:
    """Read the current projected token on each use under section 9.2."""
    try:
        token = Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise ContentFreeError("authentication-failed") from None
    if not token or any(char.isspace() for char in token):
        raise ContentFreeError("authentication-failed")
    return token


class ProjectedTokenAuth(httpx.Auth):
    """Attach the latest projected service-account token under section 9.2."""

    def __init__(self, path: str | Path) -> None:
        """Set the path of the audience-bound token under section 9.2."""
        self._path = path

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        """Reread the token for each request under section 9.2."""
        request.headers["Authorization"] = "Bearer " + projected_token(self._path)
        yield request


def create_service_token_validator(
    *,
    audience: str,
    service_account_units: Mapping[str, str],
    token_path: str | Path = _DEFAULT_TOKEN_PATH,
    ca_path: str | Path = _DEFAULT_CA_PATH,
    token_review_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ServiceTokenValidator:
    """Create an HTTPS TokenReview validator with a rotating API token under section 9.2."""
    if token_review_url is None:
        host = os.environ.get("KUBERNETES_SERVICE_HOST", "")
        port = os.environ.get("KUBERNETES_SERVICE_PORT", "")
        if not host or not port.isdecimal():
            raise ValueError("Kubernetes service host and port are required")
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        token_review_url = f"https://{host}:{port}/apis/authentication.k8s.io/v1/tokenreviews"
    parts = urlsplit(token_review_url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError("TokenReview requires an HTTPS URL without credentials")
    client = httpx.Client(
        verify=str(ca_path),
        auth=ProjectedTokenAuth(token_path),
        timeout=5,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    )
    return ServiceTokenValidator(
        token_review_url=token_review_url,
        audience=audience,
        service_account_units=service_account_units,
        client=client,
    )
