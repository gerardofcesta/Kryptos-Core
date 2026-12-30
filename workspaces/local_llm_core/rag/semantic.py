"""
Search by meaning over the documents in memory, with an embedding model already installed in the local engine.

Nothing is ever downloaded. Vectors live in RAM beside their passage and are erased with it. Whatever goes wrong, the
word search still answers and the result says which of the two was used.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from array import array
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import httpx

from ..config import SEARCH_ONLY_NAMES, SETTINGS
from ..prompt_firewall import redact_text

if TYPE_CHECKING:
    from .store import GhostRagStore

_BATCH = 16
_BATCH_SECONDS = 60
_WAIT_SECONDS = 5.0
_PAUSE_SECONDS = 60.0
# Some models expect a prefix that tells questions from documents: (part of the name, question, document).
_PREFIXES = (
    ("nomic-embed", "search_query: ", "search_document: "),
    ("e5-", "query: ", "passage: "),
    ("mxbai-embed", "Represent this sentence for searching relevant passages: ", ""),
    (
        "qwen3-embedding",
        "Instruct: Given a question, retrieve passages of the documents that answer it\nQuery:",
        "",
    ),
)


@dataclass(frozen=True)
class SemanticState:
    """
    `status` is `ready`, `indexing`, `off` (by choice), `off_single_model` (it would unload the chat model),
    `no_model`, `heavy_engine_active`, `engine_error`, `stopped` (by the user) or `not_in_vault`.
    """

    status: str
    model: str | None = None
    ready: int = 0
    total: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "model": self.model, "ready": self.ready, "total": self.total}


class _EngineError(Exception):
    pass


def _setting() -> str:
    """Return `on`, `off` or `off_single_model`."""
    value = os.environ.get("KRYPTOS_RAG_SEMANTIC", "auto").strip().lower()
    if value in ("0", "false", "no", "off"):
        return "off"
    if value in ("1", "true", "yes", "on"):
        return "on"
    # With one model at a time, every question would unload the chat model to load the embedding one.
    return "off_single_model" if os.environ.get("OLLAMA_MAX_LOADED_MODELS", "").strip() == "1" else "on"


async def _find_model() -> tuple[Any, str] | str:
    """Return the engine and the model to use, or the reason why there is none."""
    from ..engine.coordinator import get_gateway_coordinator

    coordinator = get_gateway_coordinator()
    if await coordinator.colibri.health():
        return "heavy_engine_active"
    wanted = SETTINGS.embedding_model
    for backend in (coordinator.ollama, coordinator.lmstudio):
        names = await backend.list_models()
        for name in names:
            if name in (wanted, f"{wanted}:latest"):
                return backend, name
        for name in names:
            if any(part in name.lower() for part in SEARCH_ONLY_NAMES):
                return backend, name
    return "no_model"


async def _embed(backend: Any, model: str, texts: list[str], *, question: bool) -> list[array[float]]:
    prefix = next((pair[0 if question else 1] for name, *pair in _PREFIXES if name in model.lower()), "")
    # Always masked: vectors are made once, and the filter may be turned on later.
    masked = await asyncio.to_thread(lambda: [prefix + redact_text(text)[0] for text in texts])
    try:
        status, data = await asyncio.wait_for(backend.embeddings({"model": model, "input": masked}), _BATCH_SECONDS)
        if status != 200:
            raise _EngineError(f"HTTP {status}")
        items = sorted(data["data"], key=lambda item: item.get("index", 0))
        vectors = [_unit_vector(item["embedding"]) for item in items]
    except (httpx.HTTPError, TimeoutError, OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _EngineError(type(exc).__name__) from exc
    if len(vectors) != len(texts) or len({len(vector) for vector in vectors}) != 1:
        raise _EngineError("unexpected number of vectors")
    return vectors


def _unit_vector(values: list[float]) -> array[float]:
    norm = math.sqrt(math.fsum(value * value for value in values))
    if not norm or not math.isfinite(norm):
        raise ValueError("empty vector")
    return array("f", [value / norm for value in values])


class SemanticIndex:
    """Fill in the missing vectors of a Ghost store in the background, a few passages at a time."""

    def __init__(self, store: GhostRagStore) -> None:
        self._store = store
        self._task: asyncio.Task[None] | None = None
        self._backend: Any = None
        self._stopped = False
        self._retry_at = 0.0
        self._state = SemanticState("off")

    def documents_added(self) -> SemanticState:
        """Prepare new documents. An upload also cancels an earlier stop and the pause after an error."""
        self._stopped = False
        self._retry_at = 0.0
        return self._start()

    def _start(self) -> SemanticState:
        """Start preparing what is missing, without waiting."""
        setting = _setting()
        if setting != "on":
            self._state = SemanticState(setting)
        elif not (
            self._stopped
            or self._is_running()
            or time.monotonic() < self._retry_at
            or (self._state.status == "ready" and self._is_complete())
        ):
            self._state = replace(self._state, status="indexing")
            self._task = asyncio.create_task(self._prepare())
        return self.state()

    def state(self) -> SemanticState:
        if self._state.model is None:
            return self._state
        ready, total = self._store.count_vectors(self._state.model)
        return replace(self._state, ready=ready, total=total)

    def stop(self) -> SemanticState:
        """Stop preparing vectors until the next upload. Those already made are kept."""
        self._stopped = True
        if self._is_running() and self._task is not None:
            self._task.cancel()
        self._state = replace(self._state, status="stopped")
        return self.state()

    def _is_running(self) -> bool:
        return (
            self._task is not None and not self._task.done() and self._task.get_loop() is asyncio.get_running_loop()
        )

    def _is_complete(self) -> bool:
        ready, total = self._store.count_vectors(self._state.model or "")
        return ready == total

    async def _prepare(self) -> None:
        try:
            found = await _find_model()
            if isinstance(found, str):
                self._give_up(found, None)
                return
            self._backend, model = found
            self._state = SemanticState("indexing", model)
            while missing := await asyncio.to_thread(self._store.passages_without_vector, model, _BATCH):
                vectors = await _embed(self._backend, model, [text for _, text in missing], question=False)
                self._store.add_vectors(model, [chunk for chunk, _ in missing], vectors)
            self._state = replace(self._state, status="ready")
        except _EngineError:
            self._give_up("engine_error", self._state.model)

    def _give_up(self, reason: str, model: str | None) -> None:
        self._state = SemanticState(reason, model)
        self._retry_at = time.monotonic() + _PAUSE_SECONDS

    async def question_vector(self, question: str) -> tuple[SemanticState, array[float] | None]:
        """Wait a little for the vectors and return the one of the question, or None if words must do."""
        state = self._start()
        if self._is_running() and self._task is not None:
            await asyncio.wait({self._task}, timeout=_WAIT_SECONDS)
            state = self.state()
        if state.status != "ready" or state.model is None or not state.total:
            return state, None
        try:
            return state, (await _embed(self._backend, state.model, [question], question=True))[0]
        except _EngineError:
            self._give_up("engine_error", state.model)
            return self.state(), None
