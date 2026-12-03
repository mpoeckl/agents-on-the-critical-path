import json
from pathlib import Path
from typing import Any

import httpx
from critical_path.models.smoke import run_smoke

_ROOT = Path(__file__).resolve().parents[3]
_CONFIG = _ROOT / "config" / "models"


def _transport(mismatch: bool = False) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        name = (
            "different-model"
            if mismatch and request.url.path.endswith("/chat/completions")
            else body["model"]
        )
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "id": "smoke",
                    "object": "chat.completion",
                    "created": 0,
                    "model": name,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": '{"ok":true}'},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.1] * 384}],
                "model": name,
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    return httpx.MockTransport(handle)


def _settings(monkeypatch: Any, token_path: str) -> None:
    monkeypatch.setenv("MODEL_ENDPOINT_REASONING", "https://reasoning.example/v1")
    monkeypatch.setenv("MODEL_ENDPOINT_EMBEDDING", "https://embedding.example/v1")
    monkeypatch.setattr(
        "critical_path.models.smoke.model_settings_from_environment",
        lambda: {"token_path": token_path, "ca_file": None, "client_id": None},
    )


def test_smoke_checks_each_role_without_emitting_content(tmp_path: Path, monkeypatch: Any) -> None:
    token = tmp_path / "token"
    token.write_text("test-token", encoding="utf-8")
    _settings(monkeypatch, str(token))
    client = httpx.Client(transport=_transport())
    rows, exit_code = run_smoke(
        "local", model_directory=_CONFIG, environment="tier-a", http_client=client
    )
    assert exit_code == 0
    assert [row["role"] for row in rows] == ["reasoning", "embedding"]
    assert all(row["outcome"] == "ok" for row in rows)
    assert all(row["reportedModel"] == row["expectedModel"] for row in rows)
    assert "test-token" not in json.dumps(rows)
    client.close()


def test_smoke_fails_on_reported_model_change(tmp_path: Path, monkeypatch: Any) -> None:
    token = tmp_path / "token"
    token.write_text("test-token", encoding="utf-8")
    _settings(monkeypatch, str(token))
    client = httpx.Client(transport=_transport(mismatch=True))
    rows, exit_code = run_smoke(
        "local", model_directory=_CONFIG, environment="tier-a", http_client=client
    )
    assert exit_code == 1
    assert rows[0]["outcome"] == "model-changed"
    assert rows[1]["outcome"] == "ok"
    client.close()
