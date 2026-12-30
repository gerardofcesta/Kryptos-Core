"""Requests to 127.0.0.1 must never travel through a system proxy: they carry the key and the user's text."""

from __future__ import annotations

import asyncio
import pathlib
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from workspaces.local_llm_core import cli
from workspaces.local_llm_core.services import model_manager, tuning_bounds


def _record_clients(monkeypatch: pytest.MonkeyPatch, name: str, reply: Callable[[httpx.Request], httpx.Response]) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    real = getattr(httpx, name)

    def build(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return real(**kwargs, transport=httpx.MockTransport(reply))

    monkeypatch.setattr(httpx, name, build)
    return seen


def test_cli_chat_ignores_the_system_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _record_clients(monkeypatch, "Client", lambda _r: httpx.Response(200, json={"choices": []}))
    monkeypatch.setattr("workspaces.local_llm_core.runtime_state.read_token_for_url", lambda _url: "test-key")
    assert cli.main(["chat", "--base-url", "http://127.0.0.1:1", "hello"]) == 0
    assert [kwargs.get("trust_env") for kwargs in seen] == [False]


def test_ollama_pull_ignores_the_system_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setattr(model_manager, "refuse_cloud_model", lambda *_a: None)
    monkeypatch.setattr(model_manager, "_ollama_has_model", lambda _name: False)

    async def pull() -> list[Any]:
        prepared = await model_manager.prepare_model_download(ollama_tag="m:latest", models_dir=tmp_path)
        seen = _record_clients(monkeypatch, "AsyncClient", lambda _r: httpx.Response(200, content=b'{"status":"success"}\n'))
        async for _ in model_manager.stream_resumable_model_download(
            prepared["download_token"], confirm_authorize=True, models_dir=tmp_path
        ):
            pass
        return [kwargs.get("trust_env") for kwargs in seen if "base_url" in kwargs]

    assert asyncio.run(pull()) == [False]


def test_ollama_probes_use_the_configured_address(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, int]] = []

    def probe(host: str, port: int, *_a: Any, **_k: Any) -> tuple[bool, int, None, str]:
        asked.append((host, port))
        return False, 0, None, "offline"

    for module in (model_manager, tuning_bounds):
        monkeypatch.setattr(module, "_http_json", probe)
        monkeypatch.setattr(module, "OLLAMA_HOST", "localhost", raising=False)
        monkeypatch.setattr(module, "OLLAMA_PORT", 4321, raising=False)
    model_manager.get_annotated_model_catalog()
    tuning_bounds.compute_tuning_bounds()
    assert set(asked) == {("localhost", 4321)}
