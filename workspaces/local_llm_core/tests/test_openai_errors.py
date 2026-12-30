"""Errors follow the OpenAI format and carry an HTTP status, also when the answer was to be streamed."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import cloud_guard
from workspaces.local_llm_core.engine.backends import EngineHTTPError
from workspaces.local_llm_core.engine.backends._base import OpenAICompatibleBackend
from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body

CHAT = "/v1/chat/completions"


@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        (CHAT, {"messages": []}, "model"),
        (CHAT, {"model": "m", "messages": "secret-text"}, "messages"),
        ("/v1/embeddings", {"model": "m"}, "input"),
    ],
)
def test_invalid_requests_use_the_openai_format(client: TestClient, path: str, body: dict[str, Any], field: str) -> None:
    res = client.post(path, json=body)
    error = res.json()["error"]
    assert res.status_code == 400
    assert (error["type"], error["param"]) == ("invalid_request_error", field)
    assert field in error["message"]
    assert "secret-text" not in res.text


def test_unreadable_json_uses_the_openai_format(client: TestClient) -> None:
    res = client.post(CHAT, content=b"{", headers={"Content-Type": "application/json"})
    assert (res.status_code, res.json()["error"]["type"]) == (400, "invalid_request_error")


def test_other_routes_keep_their_format(client: TestClient) -> None:
    assert client.post("/api/benchmark/run", json={"max_tokens": "x"}).status_code == 422


def _failing(error: Exception, delay: float = 0.0) -> Callable[..., AsyncIterator[bytes]]:
    async def stream(_payload: dict[str, Any]) -> AsyncIterator[bytes]:
        await asyncio.sleep(delay)
        raise error
        yield b""

    return stream


@pytest.mark.parametrize("model", ["m", "local-fast"])
@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (EngineHTTPError(404, {"error": {"message": "model 'm' not found"}}), 404, "model_not_found"),
        (EngineHTTPError(500, {"error": {"message": "out of memory"}}), 500, "backend_error"),
        (EngineHTTPError(403, {"error": {"message": "no", "code": cloud_guard.CLOUD_MODEL_CODE}}), 403, cloud_guard.CLOUD_MODEL_CODE),
        (httpx.ConnectError("closed"), 503, "backend_unreachable"),
    ],
)
def test_stream_that_cannot_start_has_a_real_status(
    client: TestClient, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, model: str, error: Exception, status: int, code: str
) -> None:
    monkeypatch.setattr(get_gateway_coordinator().ollama, "chat_completions_stream", _failing(error))
    res = client.post(CHAT, json=chat_body(model=model, stream=True))
    assert (res.status_code, res.json()["error"]["code"]) == (status, code)


def test_late_failure_is_reported_inside_the_stream(client: TestClient, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    error = EngineHTTPError(500, {"error": {"message": "out of memory"}})
    monkeypatch.setattr(get_gateway_coordinator().ollama, "chat_completions_stream", _failing(error, delay=1.5))
    res = client.post(CHAT, json=chat_body(stream=True))
    assert res.status_code == 200
    events = [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: {")]
    assert events == [{"error": {"message": "out of memory", "type": "backend_error", "code": "backend_error"}}]
    assert res.text.endswith("data: [DONE]\n\n")


def test_backend_raises_the_engine_status(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = OpenAICompatibleBackend("engine", "fast", "http://127.0.0.1:1")
    transport = httpx.MockTransport(lambda _r: httpx.Response(429, text="busy"))
    monkeypatch.setattr(backend, "_client", lambda timeout=None: httpx.AsyncClient(base_url=backend.base_url, transport=transport))

    async def read() -> None:
        async for _ in backend.chat_completions_stream({"model": "m"}):
            pass

    with pytest.raises(EngineHTTPError, match="busy") as caught:
        asyncio.run(read())
    assert caught.value.status_code == 429
