"""Search by meaning: the mechanism only. A made-up engine returns vectors chosen here, so quality is not measured."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.engine import coordinator
from workspaces.local_llm_core.rag import semantic
from workspaces.local_llm_core.rag.search import fuse
from workspaces.local_llm_core.rag.store import RagStoreManager

from .test_rag_documents import api  # noqa: F401 - fixture.

IBAN = "IT60X0542811101000000123456"
MEANINGS = ({"boat", "vessel", "ship"}, {"apple", "fruit"}, {"tax", "levy"})


class Engine:
    """Vectors with one axis for each group of synonyms."""

    def __init__(self) -> None:
        self.models = ["local-worker:latest", "nomic-embed-text:latest"]
        self.received: list[str] = []
        self.answer: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]] = self.vectors
        self.delay = 0.0

    async def health(self) -> bool:
        return False

    async def list_models(self) -> list[str]:
        return self.models

    async def embeddings(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        assert len(payload["input"]) <= 16
        self.received += payload["input"]
        await asyncio.sleep(self.delay)
        return self.answer(payload)

    def vectors(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        texts = [set(text.lower().split()) for text in payload["input"]]
        data = [
            {"index": n, "embedding": [0.01, *(float(len(words & group)) for group in MEANINGS)]}
            for n, words in enumerate(texts)
        ]
        return 200, {"data": data[::-1]}


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Engine:
    engine = Engine()
    empty = SimpleNamespace(health=engine.health, list_models=lambda: asyncio.sleep(0, []))
    fake = SimpleNamespace(colibri=empty, ollama=engine, lmstudio=empty)
    monkeypatch.setattr(coordinator, "get_gateway_coordinator", lambda: fake)
    monkeypatch.setenv("KRYPTOS_RAG_SEMANTIC", "on")
    monkeypatch.setattr(semantic, "_WAIT_SECONDS", 1.0)
    return engine


def filled() -> RagStoreManager:
    manager = RagStoreManager()
    for name, text in (("sea.md", "the vessel left"), ("food.md", "a fruit salad"), ("law.md", "the new levy")):
        manager.ingest(text, name)
    return manager


def test_synonyms_are_found_and_the_answer_says_how(engine: Engine) -> None:
    manager = filled()
    found = asyncio.run(manager.find("boat"))
    assert found.mode == "hybrid"
    assert (found.hits[0].source_file, found.hits[0].matched_by) == ("sea.md", "meaning")
    assert found.semantic.to_dict() == {
        "status": "ready", "model": "nomic-embed-text:latest", "ready": 3, "total": 3
    }  # fmt: skip
    assert engine.received[0].startswith("search_document: ")
    assert engine.received[-1] == "search_query: boat"
    assert asyncio.run(manager.find("vessel")).hits[0].matched_by == "both"
    assert asyncio.run(manager.find("boat", semantic=False)).mode == "lexical"


def _broken(error: Exception) -> Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]:
    def answer(_: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raise error

    return answer


@pytest.mark.parametrize(
    "answer",
    [
        _broken(httpx.ConnectError("refused")),
        lambda _: (500, {"error": "out of memory"}),
        lambda _: (200, {}),
        lambda _: (200, {"data": [{"index": 0, "embedding": []}]}),
        lambda _: (200, {"data": [{"index": 0, "embedding": [float("nan")]}] * 3}),
        lambda _: (200, {"data": [{"index": 0, "embedding": "text"}] * 3}),
        lambda _: (200, {"data": []}),
    ],
)
def test_a_failing_engine_leaves_the_word_search(engine: Engine, answer: Any) -> None:
    engine.answer = answer
    manager = filled()
    found = asyncio.run(manager.find("vessel"))
    assert (found.mode, found.semantic.status) == ("lexical", "engine_error")
    assert found.hits[0].source_file == "sea.md"
    calls = len(engine.received)
    asyncio.run(manager.find("vessel"))
    assert len(engine.received) == calls


def test_engine_that_fails_only_on_the_question(engine: Engine) -> None:
    manager = filled()
    asyncio.run(manager.find("vessel"))
    engine.answer = lambda _: (500, {})
    found = asyncio.run(manager.find("vessel"))
    assert (found.mode, found.semantic.status, found.hits[0].source_file) == ("lexical", "engine_error", "sea.md")


def test_ollama_cloud_models_never_receive_the_documents(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    from workspaces.local_llm_core.engine.backends.ollama import OllamaBackend

    asked: list[str] = []
    remote = {"name": "qwen3-embedding:latest", "remote_host": "https://ollama.com"}

    class Ollama(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            body = json.dumps({"models": [{"name": "embed-large:cloud"}, remote]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            asked.append(self.path)
            self.send_error(500)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        backend = OllamaBackend(f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setattr(coordinator.get_gateway_coordinator(), "ollama", backend)
        found = asyncio.run(filled().find("vessel"))
    finally:
        server.shutdown()
        server.server_close()
    assert (found.mode, found.semantic.status) == ("lexical", "no_model")
    assert asked == ["/api/tags"]


def test_nothing_is_asked_without_a_model_or_against_the_settings(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.models = ["local-worker:latest"]
    assert asyncio.run(filled().find("vessel")).semantic.status == "no_model"
    engine.models = ["bge-m3:latest"]
    monkeypatch.setenv("KRYPTOS_RAG_SEMANTIC", "off")
    assert asyncio.run(filled().find("vessel")).semantic.status == "off"
    monkeypatch.setenv("KRYPTOS_RAG_SEMANTIC", "auto")
    monkeypatch.setenv("OLLAMA_MAX_LOADED_MODELS", "1")
    assert asyncio.run(filled().find("vessel")).semantic.status == "off_single_model"
    assert engine.received == []
    monkeypatch.setenv("OLLAMA_MAX_LOADED_MODELS", "2")
    assert asyncio.run(filled().find("vessel")).semantic.model == "bge-m3:latest"


def test_slow_engine_answers_with_words_and_finishes_later(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(semantic, "_WAIT_SECONDS", 0.05)
    engine.delay = 0.3

    async def scenario() -> None:
        manager = filled()
        found = await manager.find("boat")
        assert (found.mode, found.semantic.status, found.semantic.ready) == ("lexical", "indexing", 0)
        await asyncio.sleep(0.5)
        assert (await manager.find("boat")).mode == "hybrid"

    asyncio.run(scenario())


def test_stopping_and_clearing_end_the_work(engine: Engine) -> None:
    async def scenario() -> None:
        manager = RagStoreManager()
        manager.ingest("vessel " * 100_000, "long.md", target_tokens=50)
        engine.delay = 0.02
        manager.semantic.documents_added()
        await asyncio.sleep(0.2)
        state = manager.semantic.stop()
        assert (state.status, 0 < state.ready < state.total) == ("stopped", True)
        calls = len(engine.received)
        await asyncio.sleep(0.1)
        assert (await manager.find("vessel")).mode == "lexical"
        assert len(engine.received) == calls

        manager.semantic.documents_added()
        await asyncio.sleep(0.1)
        chunk = next(manager.ghost._all_chunks_locked())
        vector = chunk.vector
        assert vector is not None and any(vector)
        manager.clear()
        assert not any(vector)
        await asyncio.sleep(0.2)
        calls = len(engine.received)
        await asyncio.sleep(0.1)
        assert len(engine.received) == calls

    asyncio.run(scenario())


def test_text_for_the_embedding_model_is_masked(engine: Engine) -> None:
    manager = RagStoreManager()
    manager.ingest(f"Pay the levy to {IBAN}", "a.md")
    asyncio.run(manager.find(f"which levy goes to {IBAN}"))
    assert len(engine.received) == 2
    assert IBAN not in json.dumps(engine.received)


def test_vault_uses_words_only(engine: Engine, tmp_path: Any) -> None:
    manager = RagStoreManager(vault_root=tmp_path)
    manager.ingest("the vessel left", "a.md", mode="vault")
    found = asyncio.run(manager.find("vessel", mode="vault"))
    assert (found.mode, found.semantic.status, len(found.hits)) == ("lexical", "not_in_vault", 1)
    assert engine.received == []


def test_fusion_prefers_what_both_searches_find() -> None:
    assert [item[1:] for item in fuse([(9.0, "a"), (8.0, "b")], [(0.9, "c"), (0.8, "b")])] == [
        ("b", "both"), ("a", "words"), ("c", "meaning")
    ]  # fmt: skip


def test_the_closest_in_meaning_stays_near_the_top() -> None:
    """A question in another language shares only a few common words with many passages."""
    mediocre = [f"m{n}" for n in range(30)]
    by_words = [(1.0 - n / 100, name) for n, name in enumerate(mediocre)]
    by_meaning = [(0.9, "right"), *((0.5 - n / 100, name) for n, name in enumerate(reversed(mediocre)))]
    assert "right" in [item[1] for item in fuse(by_words, by_meaning)[:3]]


def test_routes(api: TestClient, engine: Engine) -> None:  # noqa: F811
    files = [{"filename": "sea.md", "content": "the vessel left"}, {"filename": "food.md", "content": "fruit"}]
    api.post("/api/chat/ephemeral-docs", json={"files": files})
    deadline = time.monotonic() + 5
    while api.get("/api/rag/status").json()["semantic"]["status"] != "ready" and time.monotonic() < deadline:
        time.sleep(0.02)
    answer = api.post("/api/chat/ephemeral-docs/query", json={"query": "boat"}).json()
    assert (answer["search_mode"], answer["results"][0]["source_file"]) == ("hybrid", "sea.md")
    assert api.post("/api/chat/ephemeral-docs/query", json={"query": "boat", "semantic": False}).json()["count"] == 0
    assert api.post("/api/rag/index/stop", json={}).json()["semantic"]["status"] == "stopped"
