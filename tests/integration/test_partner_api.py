"""Verify partner API authentication and partitioning under sections 9.5 and 9.10."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import partner_exchange.app as partner_exchange_app
import pytest
import yaml
from critical_path.core.canonical import content_hash
from fastapi.testclient import TestClient

from tests.integration.conftest import PartnerTokens

pytestmark = pytest.mark.integration
MESSAGE = {"type": "sample-report", "references": ["sample-123"], "text": "Status received."}


@dataclass
class PartnerApi:
    client: TestClient
    tokens: PartnerTokens
    applications: tuple[str, str]
    partitions: tuple[str, str]
    created_messages: list[tuple[str, str]] = field(default_factory=list)


def _set_partition(connection: mssql_python.Connection, partition: str) -> None:
    connection.cursor().execute(
        "EXEC sys.sp_set_session_context @key=N'partner', @value=?",
        partition,
    )


@pytest.fixture
def partner_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cloud_sql_connections: dict[str, Any],
    cloud_admin_sql_connections: Any,
    partner_tokens: PartnerTokens,
) -> Any:
    partitions = (f"partner-{uuid4().hex}", f"partner-{uuid4().hex}")
    applications = (str(uuid4()), str(uuid4()))
    directory = tmp_path / "partners.yaml"
    directory.write_text(
        yaml.safe_dump(
            {
                "partners": [
                    {
                        "partition": partition,
                        "clientApplications": [application],
                        "groups": [f"{partition}-staff"],
                        "senderDomains": [f"{partition}.example.test"],
                    }
                    for partition, application in zip(partitions, applications, strict=True)
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PARTNER_DIRECTORY_FILE", str(directory))
    monkeypatch.setenv("PARTNER_TOKEN_ISSUER", partner_tokens.issuer)
    monkeypatch.setenv("PARTNER_TOKEN_AUDIENCE", partner_tokens.audience)
    monkeypatch.setenv("PARTNER_JWKS_URL", "https://partner-test.example.test/jwks")
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "test-only")
    monkeypatch.setattr(
        partner_exchange_app,
        "PartnerJwksKeySource",
        lambda _url: partner_tokens.key_source,
    )
    app = partner_exchange_app.create()
    app.state.database_connection = cloud_sql_connections["partner-exchange"]

    with TestClient(app, base_url="https://partner-exchange") as client:
        api = PartnerApi(client, partner_tokens, applications, partitions)
        try:
            yield api
        finally:
            for partition, message_id in api.created_messages:
                connection = cloud_admin_sql_connections()
                try:
                    _set_partition(connection, partition)
                    connection.cursor().execute(
                        "UPDATE xs.partner_message SET status=N'held', "
                        "updated_at=SYSUTCDATETIME() WHERE message_id=?",
                        message_id,
                    )
                    connection.commit()
                finally:
                    connection.close()


def _token(api: PartnerApi, index: int, **claims: Any) -> str:
    return api.tokens.token(
        api.applications[index],
        [f"Partner.{api.partitions[index]}"],
        **claims,
    )


def _post_message(
    api: PartnerApi,
    index: int,
    *,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    request_token = token if token is not None else _token(api, index)
    request_headers = {"Authorization": "Bearer " + request_token}
    request_headers.update(headers or {})
    response = api.client.post(
        "/partner/v1/messages",
        headers=request_headers,
        json=body if body is not None else MESSAGE,
    )
    if response.status_code == 202:
        api.created_messages.append((api.partitions[index], response.json()["messageId"]))
    return response


def _count_partition_messages(
    connection_factory: Any,
    partitions: tuple[str, str],
) -> int:
    count = 0
    for partition in partitions:
        connection = connection_factory()
        try:
            _set_partition(connection, partition)
            row = (
                connection.cursor()
                .execute(
                    "SELECT COUNT(*) FROM xs.partner_message WHERE partner = ?",
                    partition,
                )
                .fetchone()
            )
            count += int(row[0])
        finally:
            connection.close()
    return count


def test_partner_submits_message_and_reads_receipt(
    partner_api: PartnerApi,
    cloud_admin_sql_connections: Any,
) -> None:
    response = _post_message(partner_api, 0)
    assert response.status_code == 202
    message_id = response.json()["messageId"]
    assert response.json()["status"] == "received"

    connection = cloud_admin_sql_connections()
    try:
        _set_partition(connection, partner_api.partitions[0])
        row = (
            connection.cursor()
            .execute(
                "SELECT partner, message_type, content, content_hash, status "
                "FROM xs.partner_message WHERE message_id = ?",
                message_id,
            )
            .fetchone()
        )
        assert row is not None
        assert row[0] == partner_api.partitions[0]
        assert row[1] == "sample-report"
        assert json.loads(row[2]) == MESSAGE
        assert row[3] == content_hash(MESSAGE)
        assert row[4] == "received"

        audit = (
            connection.cursor()
            .execute(
                "SELECT chain_id, event_type, message_id, actor, outcome "
                "FROM log.audit_record WHERE message_id = ?",
                message_id,
            )
            .fetchone()
        )
        assert audit is not None
        assert audit[0] == "unit:partner-exchange"
        assert audit[1] == "signal.received"
        assert audit[2] == message_id
        assert json.loads(audit[3]) == {
            "type": "system",
            "ref": partner_api.partitions[0],
        }
        assert audit[4] == "received"
    finally:
        connection.close()

    status_response = partner_api.client.get(
        f"/partner/v1/messages/{message_id}",
        headers={"Authorization": "Bearer " + _token(partner_api, 0)},
    )
    assert status_response.status_code == 200
    assert status_response.json() == {"messageId": message_id, "status": "received"}


def test_partition_comes_from_token_and_body_partner_is_refused(
    partner_api: PartnerApi,
    cloud_admin_sql_connections: Any,
) -> None:
    response = _post_message(
        partner_api,
        0,
        headers={"X-Partner": partner_api.partitions[1]},
    )
    assert response.status_code == 202
    message_id = response.json()["messageId"]

    connection = cloud_admin_sql_connections()
    try:
        _set_partition(connection, partner_api.partitions[0])
        row = (
            connection.cursor()
            .execute(
                "SELECT partner FROM xs.partner_message WHERE message_id = ?",
                message_id,
            )
            .fetchone()
        )
        assert row is not None and row[0] == partner_api.partitions[0]
    finally:
        connection.close()

    other_partner_response = partner_api.client.get(
        f"/partner/v1/messages/{message_id}",
        headers={"Authorization": "Bearer " + _token(partner_api, 1)},
    )
    assert other_partner_response.status_code == 404

    body_response = _post_message(
        partner_api,
        0,
        body={**MESSAGE, "partner": partner_api.partitions[1]},
    )
    assert body_response.status_code == 400
    assert body_response.json()["type"].endswith("validation")


def test_invalid_partner_tokens_are_refused_without_storage(
    partner_api: PartnerApi,
    cloud_admin_sql_connections: Any,
) -> None:
    expired = int(datetime.now(UTC).timestamp()) - 60
    cases = (
        (_token(partner_api, 0, aud="another-audience"), 401, "authentication-failed"),
        (
            _token(partner_api, 0, iss="https://another-issuer.example.test"),
            401,
            "authentication-failed",
        ),
        (_token(partner_api, 0, exp=expired), 401, "authentication-failed"),
        (_token(partner_api, 0, scp="message.write"), 401, "authentication-failed"),
        (
            partner_api.tokens.token(str(uuid4()), [f"Partner.{partner_api.partitions[0]}"]),
            403,
            "forbidden",
        ),
        (
            partner_api.tokens.token(
                partner_api.applications[0],
                [f"Partner.{partner_api.partitions[1]}"],
            ),
            403,
            "forbidden",
        ),
    )
    for token, status_code, problem in cases:
        response = _post_message(partner_api, 0, token=token)
        assert response.status_code == status_code
        assert response.json()["type"].endswith(problem)
    assert _count_partition_messages(cloud_admin_sql_connections, partner_api.partitions) == 0


def test_attachments_and_oversized_text_are_refused(
    partner_api: PartnerApi,
    cloud_admin_sql_connections: Any,
) -> None:
    attachment = _post_message(partner_api, 0, body={**MESSAGE, "attachment": "not-allowed"})
    oversized_text = _post_message(partner_api, 0, body={**MESSAGE, "text": "x" * 2001})
    for response in (attachment, oversized_text):
        assert response.status_code == 400
        assert response.json()["type"].endswith("validation")
    assert _count_partition_messages(cloud_admin_sql_connections, partner_api.partitions) == 0
