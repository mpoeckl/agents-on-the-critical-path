"""Health-only exchange service skeletons from section 15.5."""

from collections.abc import Callable

import pytest
from boundary_gateway.app import create as create_boundary_gateway
from exchange_relay.app import create as create_exchange_relay
from fastapi import FastAPI
from fastapi.testclient import TestClient
from notification_service.app import create as create_notification_service
from partner_exchange.app import create as create_partner_exchange

SERVICE_FACTORIES: list[tuple[str, Callable[[], FastAPI]]] = [
    ("boundary-gateway", create_boundary_gateway),
    ("exchange-relay", create_exchange_relay),
    ("partner-exchange", create_partner_exchange),
    ("notification-service", create_notification_service),
]


@pytest.mark.parametrize(("service", "create"), SERVICE_FACTORIES)
def test_exchange_service_skeleton_health_and_routes(
    service: str, create: Callable[[], FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep health routes available and require partner exchange configuration."""
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    app = create()

    client = TestClient(app)
    try:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == (503 if service == "partner-exchange" else 200)
        if service == "partner-exchange":
            response = client.get("/partner/v1/messages/msg-00000000000000000000000000")
            assert response.status_code == 401
    finally:
        client.close()
    assert all(
        not getattr(route, "path", "").startswith(("/api/v1", "/internal/v1"))
        for route in app.routes
    )
    assert app.title == service
