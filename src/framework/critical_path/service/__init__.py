"""Shared HTTP service foundation for sections 9.2, 9.3 and 10.1."""

from critical_path.service.app import create_app
from critical_path.service.auth import require_roles, require_service, require_user
from critical_path.service.serving import serve

__all__ = ["create_app", "require_roles", "require_service", "require_user", "serve"]
