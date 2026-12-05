import shutil
from pathlib import Path

from critical_path.security.run_tokens import LocalRunTokenKeys
from fastapi.testclient import TestClient
from tool_gateway.app import create


def test_readiness_requires_connector_and_database(monkeypatch):
    monkeypatch.delenv("CONNECTOR_HOST_URL", raising=False)
    monkeypatch.delenv("CONNECTOR_HOST_TOKEN_FILE", raising=False)
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    app = create(run_keys=LocalRunTokenKeys.generate("test", "key"))
    client = TestClient(app)
    assert client.get("/readyz").status_code == 503

    class Connection:
        def close(self):
            pass

    app.state.connection_factory = Connection
    assert client.get("/readyz").status_code == 503
    app.state.connector_client = object()
    assert client.get("/readyz").status_code == 200


def test_missing_model_role_endpoint_logs_failure_and_fails_readiness(monkeypatch, caplog):
    monkeypatch.setenv("MODEL_ENVIRONMENT", "tier-a")
    monkeypatch.delenv("MODEL_ENDPOINT_REASONING", raising=False)
    monkeypatch.delenv("MODEL_ENDPOINT_EMBEDDING", raising=False)
    caplog.set_level("ERROR", logger="tool_gateway")

    app = create(run_keys=LocalRunTokenKeys.generate("test", "key"))

    assert TestClient(app).get("/readyz").status_code == 503
    assert [record.getMessage() for record in caplog.records if record.name == "tool_gateway"] == [
        "Configuration load failed: step=model-roles error=ValueError"
    ]


def test_missing_run_keys_logs_configuration_failure(monkeypatch, caplog):
    monkeypatch.setenv("MODEL_ENVIRONMENT", "inner-loop")
    monkeypatch.delenv("RUN_TOKEN_PUBLIC_KEY_FILE", raising=False)
    caplog.set_level("ERROR", logger="tool_gateway")

    app = create()

    assert app.state.run_keys is None
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == "tool_gateway"
        and record.getMessage().startswith("Configuration load failed: step=run-keys")
    ] == ["Configuration load failed: step=run-keys error=ValueError"]


def test_unknown_workflow_tool_invalidates_configuration(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    shutil.copytree(root / "config", tmp_path / "config")
    workflow = tmp_path / "config" / "workflows" / "hello-request-1.yaml"
    workflow.write_text(workflow.read_text().replace("list_hello_options", "unknown_tool"))
    monkeypatch.setenv("CONFIG_DIRECTORY", str(tmp_path / "config"))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(root / "contracts"))
    app = create(run_keys=LocalRunTokenKeys.generate("test", "key"))
    assert not app.state.configuration_valid
