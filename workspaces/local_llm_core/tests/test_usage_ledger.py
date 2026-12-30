"""The ledger counts what was really used: no failed requests, no images read as text, no lost totals."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.routes import legacy_proxy
from workspaces.local_llm_core.services.ledger import get_cost_ledger
from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body

CHAT = "/v1/chat/completions"
IMAGE = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 400_000}}


def _totals() -> tuple[int, int]:
    totals = get_cost_ledger().get_snapshot()["totals"]
    return totals["requests"], totals["total_tokens"]


@pytest.mark.parametrize("model", ["m", "auto"])
def test_failed_requests_are_not_counted(client: TestClient, engine: FakeEngine, model: str) -> None:
    engine.status, engine.reply = 500, {"error": {"message": "x"}}
    client.post(CHAT, json=chat_body("word " * 1000, model=model))
    client.post("/v1/embeddings", json={"model": "m", "input": "word " * 1000})
    assert _totals() == (0, 0)


def test_failed_stream_is_not_counted(client: TestClient, engine: FakeEngine) -> None:
    engine.chunks = [b'data: {"error":{"message":"x"}}\n\ndata: [DONE]\n\n']
    client.post(CHAT, json=chat_body("word " * 1000, stream=True))
    assert _totals() == (0, 0)


def test_escalated_request_is_counted_once(client: TestClient, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator

    async def first_model_fails(payload: dict[str, Any], **_: Any) -> tuple[int, dict[str, Any]]:
        return (500, {"error": {"message": "x"}}) if payload["model"].startswith("local-worker") else (200, engine.reply)

    monkeypatch.setattr(get_gateway_coordinator().ollama, "chat_completions", first_model_fails)
    assert client.post(CHAT, json=chat_body(model="auto")).status_code == 200
    assert _totals() == (1, 10)
    assert get_cost_ledger().get_snapshot()["totals"]["escalations"] == 1


@pytest.mark.parametrize("stream", [False, True])
def test_images_are_not_counted_as_text(client: TestClient, engine: FakeEngine, stream: bool) -> None:
    del engine.reply["usage"]
    body = chat_body(stream=stream)
    body["messages"][0]["content"] = [{"type": "text", "text": "What is this?"}, IMAGE]
    client.post(CHAT, json=body)
    assert 0 < _totals()[1] < 50


@pytest.mark.parametrize("size", [1, 7, 60, 10_000])
def test_totals_survive_any_chunk_size(client: TestClient, engine: FakeEngine, size: int) -> None:
    raw = (
        'data: {"choices":[{"delta":{"content":"perché"}}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":2000,"completion_tokens":11}}\n\n'
        "data: [DONE]\n\n"
    ).encode()
    engine.chunks = [raw[i : i + size] for i in range(0, len(raw), size)]
    assert raw in client.post(CHAT, json=chat_body(stream=True)).content
    assert _totals() == (1, 2011)


def test_mcp_chat_is_counted(client: TestClient, engine: FakeEngine) -> None:
    call = {"name": "local_chat", "arguments": {"prompt": "hi", "model": "m"}}
    res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}, headers={"X-App-Id": "ide"})
    assert res.status_code == 200
    assert _totals() == (1, 10)
    assert get_cost_ledger().get_snapshot()["workflows"][0]["app_id"] == "ide"


@pytest.fixture()
def native(monkeypatch: pytest.MonkeyPatch) -> Callable[[list[bytes], int], None]:
    """Answer the Ollama-style routes with the given chunks."""

    def install(chunks: list[bytes], status: int = 200) -> None:
        async def body() -> AsyncIterator[bytes]:
            for chunk in chunks:
                yield chunk

        async def send(self: httpx.AsyncClient, request: httpx.Request, **_: Any) -> httpx.Response:
            return httpx.Response(status, headers={"content-type": "application/x-ndjson"}, content=body(), request=request)

        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        monkeypatch.setattr(legacy_proxy, "refuse_cloud_model", lambda *_: None)

    return install


@pytest.mark.parametrize("path", ["/api/chat", "/api/ollama/chat", "/api/generate"])
def test_ollama_style_routes_are_counted(client: TestClient, native: Callable[..., None], path: str) -> None:
    lines = [{"message": {"content": "hi"}, "done": False}, {"done": True, "prompt_eval_count": 40, "eval_count": 2}]
    raw = b"".join(json.dumps(line).encode() + b"\n" for line in lines)
    native([raw[:50], raw[50:]])
    assert client.post(path, json=chat_body()).content == raw
    assert _totals() == (1, 42)


def test_ollama_style_routes_respect_the_limit(client: TestClient, native: Callable[..., None]) -> None:
    get_cost_ledger().record_usage("a", None, model_alias="m", prompt_tokens=9, completion_tokens=0)
    native([b"{}"])
    res = client.post("/api/chat", json=chat_body(), headers={"X-App-Id": "a", "X-Budget-Max-Tokens": "5"})
    assert res.status_code == 429
