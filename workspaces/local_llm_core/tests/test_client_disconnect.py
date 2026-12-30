"""When the client goes away the engine must stop, also for answers that are not streamed."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.routes import legacy_proxy
from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body

MCP_CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "local_chat", "arguments": {"prompt": "hi", "model": "m"}},
}


@pytest.fixture()
def cancelled(engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """An engine that never finishes, and a client that has already left."""
    stopped: list[str] = []

    async def endless(*_: Any, **__: Any) -> Any:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append("engine")
            raise

    async def left(_: Request) -> bool:
        return True

    coord = get_gateway_coordinator()
    monkeypatch.setattr(coord.ollama, "chat_completions", endless)
    monkeypatch.setattr(coord.ollama, "embeddings", endless)
    monkeypatch.setattr(httpx.AsyncClient, "send", endless)
    monkeypatch.setattr(legacy_proxy, "refuse_cloud_model", lambda *_: None)
    monkeypatch.setattr(Request, "is_disconnected", left)
    yield stopped


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/chat/completions", chat_body()),
        ("/v1/chat/completions", chat_body(model="auto")),
        ("/v1/embeddings", {"model": "m", "input": "hi"}),
        ("/api/chat", chat_body(stream=False)),
        ("/api/generate", {"model": "m", "prompt": "hi", "stream": False}),
        ("/mcp", MCP_CALL),
    ],
)
def test_engine_is_stopped(client: TestClient, cancelled: list[str], path: str, body: dict[str, Any]) -> None:
    client.post(path, json=body)
    assert cancelled == ["engine"]
