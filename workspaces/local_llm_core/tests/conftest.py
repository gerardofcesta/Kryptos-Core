"""Fixtures for the gateway route tests: a signed-in client and an Ollama that answers from memory."""

from __future__ import annotations

import pathlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.security import get_gateway_token
from workspaces.local_llm_core.services.ledger import get_cost_ledger
from workspaces.local_llm_core.tests.fakes import FakeEngine


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    fake = FakeEngine()
    coord = get_gateway_coordinator()

    async def fast() -> str:
        return "fast"

    async def installed() -> list[str]:
        return ["m", "local-worker:latest", "local-general:latest", "nomic-embed-text"]

    monkeypatch.setattr(coord, "get_active_tier", fast)
    monkeypatch.setattr(coord.ollama, "list_models", installed)
    monkeypatch.setattr(coord.ollama, "chat_completions", fake.answer)
    monkeypatch.setattr(coord.ollama, "chat_completions_stream", fake.stream)
    monkeypatch.setattr(coord.ollama, "embeddings", fake.answer)
    return fake


@pytest.fixture()
def client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    monkeypatch.delenv("KRYPTOS_PROMPT_FIREWALL", raising=False)
    monkeypatch.delenv("LOCAL_LLM_PROMPT_FIREWALL", raising=False)
    get_cost_ledger().reset()
    with TestClient(create_app(), base_url="http://127.0.0.1:8787") as test_client:
        test_client.headers["X-Kryptos-Token"] = get_gateway_token()
        yield test_client
    get_cost_ledger().reset()
