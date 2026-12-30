"""Requests go to the engine that has the model: Ollama, LM Studio or llama.cpp."""

from __future__ import annotations

import pathlib
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.engine.backends.llamacpp import LlamaCppBackend
from workspaces.local_llm_core.engine.backends.lmstudio import LmStudioBackend
from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.security import get_gateway_token

CHAT = "/v1/chat/completions"


class Engines:
    """The four engines, with the models each one lists. An engine that is not listed is closed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.models: dict[str, list[str]] = {}
        self.calls: list[tuple[str, str]] = []
        coord = get_gateway_coordinator()
        for backend in (coord.ollama, coord.colibri, coord.lmstudio, coord.llamacpp):
            self._stub(monkeypatch, backend)

    def _stub(self, monkeypatch: pytest.MonkeyPatch, backend: Any) -> None:
        name = backend.name

        async def health() -> bool:
            return name in self.models

        async def list_models() -> list[str]:
            return self.models.get(name, [])

        async def chat(payload: dict[str, Any], **_: Any) -> tuple[int, dict[str, Any]]:
            self.calls.append((name, payload["model"]))
            if name != "llamacpp" and payload["model"] not in self.models.get(name, []):
                return 404, {"error": {"message": f"model '{payload['model']}' not found"}}
            return 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

        async def stream(payload: dict[str, Any]) -> AsyncIterator[bytes]:
            self.calls.append((name, payload["model"]))
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'

        async def embeddings(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            self.calls.append((name, payload["model"]))
            return 200, {"data": [{"embedding": [0.1]}]}

        for attr, fake in (
            ("health", health),
            ("list_models", list_models),
            ("chat_completions", chat),
            ("chat_completions_stream", stream),
            ("embeddings", embeddings),
        ):
            monkeypatch.setattr(backend, attr, fake)


@pytest.fixture()
def engines(monkeypatch: pytest.MonkeyPatch) -> Engines:
    return Engines(monkeypatch)


@pytest.fixture()
def client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    with TestClient(create_app(), base_url="http://127.0.0.1:8787") as test_client:
        test_client.headers["X-Kryptos-Token"] = get_gateway_token()
        yield test_client


def _ask(client: TestClient, model: str, **extra: Any) -> httpx.Response:
    return client.post(CHAT, json={"model": model, "messages": [{"role": "user", "content": "hi"}], **extra})


@pytest.mark.parametrize("engine", ["lmstudio", "llamacpp"])
@pytest.mark.parametrize("stream", [False, True])
def test_one_engine_is_enough(client: TestClient, engines: Engines, engine: str, stream: bool) -> None:
    engines.models = {engine: ["my-model"]}
    assert _ask(client, "my-model", stream=stream).status_code == 200
    assert client.post("/v1/embeddings", json={"model": "my-model", "input": "hi"}).status_code == 200
    assert engines.calls == [(engine, "my-model")] * 2


def test_model_decides_the_engine_when_several_are_open(client: TestClient, engines: Engines) -> None:
    engines.models = {"ollama": ["a:latest", "both"], "lmstudio": ["b", "both"], "llamacpp": ["c"]}
    for model in ("a", "b", "c", "both"):
        assert _ask(client, model).status_code in (200, 404)
    assert engines.calls == [("ollama", "a"), ("lmstudio", "b"), ("llamacpp", "c"), ("ollama", "both")]


@pytest.mark.parametrize("alias", ["auto", "local-fast"])
def test_short_names_follow_the_configured_model(
    client: TestClient, engines: Engines, monkeypatch: pytest.MonkeyPatch, alias: str
) -> None:
    monkeypatch.setenv("LOCAL_FAST_MODEL", "b")
    engines.models = {"ollama": ["a"], "lmstudio": ["b"]}
    assert _ask(client, alias).status_code == 200
    assert engines.calls == [("lmstudio", "b")]


@pytest.mark.parametrize("alias", ["auto", "local-fast", "local-balanced"])
def test_short_names_without_a_setting_use_an_installed_model(
    client: TestClient, engines: Engines, monkeypatch: pytest.MonkeyPatch, alias: str
) -> None:
    monkeypatch.delenv("LOCAL_FAST_MODEL", raising=False)
    monkeypatch.delenv("LOCAL_BALANCED_MODEL", raising=False)
    engines.models = {"ollama": ["nomic-embed-text:latest", "latest-one", "older"], "lmstudio": ["b"]}
    assert _ask(client, alias).status_code == 200
    engines.models = {"ollama": ["nomic-embed-text:latest"], "lmstudio": ["b"]}
    assert _ask(client, alias).status_code == 200
    assert engines.calls == [("ollama", "latest-one"), ("lmstudio", "b")]
    # A model chosen by the user is never replaced: the answer says that it is missing.
    monkeypatch.setenv("LOCAL_FAST_MODEL", "chosen")
    refused = _ask(client, "local-fast")
    assert refused.status_code == 404 and "chosen" in refused.json()["error"]["message"]


def test_auto_does_not_ask_the_only_model_twice(client: TestClient, engines: Engines, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LOCAL_FAST_MODEL", raising=False)
    monkeypatch.delenv("LOCAL_BALANCED_MODEL", raising=False)
    engines.models = {"ollama": ["only"]}
    answer = _ask(client, "auto", response_format={"type": "json_object"})  # "ok" is not JSON: a larger model is wanted
    assert answer.status_code == 200 and answer.headers["X-Cascade-Reason"].startswith("schema_failure")
    assert engines.calls == [("ollama", "only")]


def test_unknown_model_goes_to_ollama_first_then_to_the_open_engine(client: TestClient, engines: Engines) -> None:
    engines.models = {"ollama": ["a"], "lmstudio": ["b"]}
    assert _ask(client, "nowhere").status_code == 404
    engines.models = {"lmstudio": ["b"]}
    get_gateway_coordinator().forget_status()
    assert _ask(client, "nowhere").status_code == 404
    assert engines.calls == [("ollama", "nowhere"), ("lmstudio", "nowhere")]


def test_cloud_models_never_move_to_another_engine(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    coord = get_gateway_coordinator()
    refuse = coord.ollama.chat_completions  # the real one, which refuses cloud names before any network call
    engines = Engines(monkeypatch)
    monkeypatch.setattr(coord.ollama, "chat_completions", refuse)
    engines.models = {"lmstudio": ["b"]}
    res = _ask(client, "big:120b-cloud")
    assert (res.status_code, res.json()["error"]["code"]) == (403, "cloud_model_refused")
    assert engines.calls == []


def test_no_engine_is_reported_as_offline(client: TestClient, engines: Engines) -> None:
    res = _ask(client, "a")
    assert (res.status_code, res.json()["error"]["code"]) == (503, "backend_offline")


def test_every_engine_is_listed(client: TestClient, engines: Engines) -> None:
    engines.models = {"ollama": ["a"], "lmstudio": ["b"], "llamacpp": ["c"]}
    listed = {m["id"]: m["owned_by"] for m in client.get("/v1/models").json()["data"] if not m["virtual"]}
    assert listed == {"a": "ollama", "b": "lmstudio", "c": "llamacpp"}


@pytest.mark.parametrize("backend", [LmStudioBackend("http://127.0.0.1:1"), LlamaCppBackend("http://127.0.0.1:1")])
def test_another_program_on_the_port_is_not_an_engine(monkeypatch: pytest.MonkeyPatch, backend: Any) -> None:
    import asyncio

    async def answers(reply: httpx.Response) -> bool:
        async def probe(*_: Any) -> httpx.Response:
            return reply

        monkeypatch.setattr(backend, "_probe", probe)
        return await backend.health()

    assert asyncio.run(answers(httpx.Response(200, text="<html>a web page</html>"))) is False
    assert asyncio.run(answers(httpx.Response(200, json={"data": []}))) is True


def test_llamacpp_model_paths_are_shortened(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    backend = LlamaCppBackend("http://127.0.0.1:1")

    async def probe(*_: Any) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": r"D:\models\qwen.gguf"}, {"id": "/opt/m/phi.gguf"}, {"id": "org/name"}]})

    monkeypatch.setattr(backend, "_probe", probe)
    assert asyncio.run(backend.list_models()) == ["qwen.gguf", "phi.gguf", "org/name"]
