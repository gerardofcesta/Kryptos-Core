"""Ollama cloud models answer on 127.0.0.1 but run elsewhere: no text may reach them."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workspaces.local_llm_core import cloud_guard
from workspaces.local_llm_core.engine.backends import EngineHTTPError
from workspaces.local_llm_core.engine.backends.ollama import OllamaBackend
from workspaces.local_llm_core.routes import legacy_proxy

REMOTE = {"remote_model": "big", "remote_host": "https://ollama.com:443"}
SECRET = "confidential text"


class FakeOllama:
    """Local server with one local model and one cloud model behind an ordinary name."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None: ...

            def reply(self, status: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                names = {"small:latest": {}, "alias:latest": REMOTE, "gpt-oss:120b-cloud": {}}
                self.reply(200, {"models": [{"name": n, "size": 1, **extra} for n, extra in names.items()]})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/api/show":
                    fake.texts.append(json.dumps(body))
                    self.reply(200, {"message": {"content": "ok"}, "choices": [], "data": []})
                elif body["model"] == "broken:latest":
                    self.reply(500, {"error": "unreadable"})
                elif body["model"] == "missing:latest":
                    self.reply(404, {"error": "not found"})
                else:
                    self.reply(200, REMOTE if body["model"] == "alias:latest" else {"details": {}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def ollama() -> Iterator[FakeOllama]:
    fake = FakeOllama()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


CLOUD = ["alias:latest", "gpt-oss:120b-cloud", "glm-4.6:cloud"]


@pytest.mark.parametrize("model", [*CLOUD, "broken:latest"])
def test_gateway_backend_sends_no_text(ollama: FakeOllama, model: str) -> None:
    backend = OllamaBackend(ollama.base)
    payload = {"model": model, "messages": [{"role": "user", "content": SECRET}], "input": SECRET}

    async def run() -> tuple[int, int]:
        chat, _ = await backend.chat_completions(payload)
        embed, _ = await backend.embeddings(payload)
        with pytest.raises(EngineHTTPError) as refused:
            async for _ in backend.chat_completions_stream(payload):
                pass
        assert refused.value.status_code == 403
        assert refused.value.data["error"]["code"] == cloud_guard.CLOUD_MODEL_CODE
        return chat, embed

    assert asyncio.run(run()) == (403, 403)
    assert ollama.texts == []


@pytest.mark.parametrize("path", ["/api/chat", "/api/generate", "/api/ollama/chat", "/api/ollama/generate"])
def test_ollama_style_routes_send_no_text(
    ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(legacy_proxy, "OLLAMA_BASE", ollama.base)
    app = FastAPI()
    app.include_router(legacy_proxy.router)
    client = TestClient(app)
    for model in CLOUD:
        assert client.post(path, json={"model": model, "prompt": SECRET}).status_code == 403
    assert ollama.texts == []
    assert client.post(path, json={"model": "small:latest", "prompt": "hello"}).status_code == 200
    assert len(ollama.texts) == 1
    assert [m["name"] for m in client.get("/api/tags").json()["models"]] == ["small:latest"]


def test_local_models_still_work(ollama: FakeOllama) -> None:
    backend = OllamaBackend(ollama.base)
    status, _ = asyncio.run(backend.chat_completions({"model": "small:latest", "messages": []}))
    assert status == 200
    assert asyncio.run(backend.list_models()) == ["small:latest"]
    assert cloud_guard.refuse_cloud_model(ollama.base, "missing:latest") is None
    assert cloud_guard.refuse_cloud_model("http://127.0.0.1:9", "small:latest") is None
