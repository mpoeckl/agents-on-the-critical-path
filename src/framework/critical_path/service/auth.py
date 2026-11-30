"""Authentication and authorisation under sections 9.2, 9.3 and 10.1."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request

from critical_path.core.errors import ContentFreeError
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, separator, token = header.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token or token.strip() != token:
        raise ContentFreeError("authentication-failed")
    return token


def require_user(request: Request) -> UserIdentity:
    """Validate only an Authorization bearer token under section 10.1."""
    validator = request.app.state.user_validator
    if validator is None:
        raise ContentFreeError("authentication-failed")
    return validator.validate(_bearer(request))  # type: ignore[no-any-return]


def require_roles(*roles: str) -> Callable[..., UserIdentity]:
    """Require at least one of the specified app roles under section 10.1."""

    def check(user: Annotated[UserIdentity, Depends(require_user)]) -> UserIdentity:
        if not user.app_roles.intersection(roles):
            raise ContentFreeError("forbidden")
        return user

    return check


def require_service(operation: str) -> Callable[..., ServiceIdentity]:
    """Validate a service token and its operation under sections 9.2 and 9.3."""

    def check(request: Request) -> ServiceIdentity:
        validator = request.app.state.service_validator
        permissions = request.app.state.permissions
        if validator is None or permissions is None:
            raise ContentFreeError("authentication-failed")
        identity: ServiceIdentity = validator.validate(_bearer(request))
        permissions.authorise(identity.unit, operation)
        return identity

    return check
