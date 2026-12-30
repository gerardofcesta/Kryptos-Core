"""Engine status checks: quick when an engine is closed, patient when it is busy, asked once every few seconds."""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Iterator

import pytest

from workspaces.local_llm_core.engine.backends._base import OpenAICompatibleBackend
from workspaces.local_llm_core.engine.coordinator import GatewayEngineCoordinator
from workspaces.local_llm_core.services import telemetry


@pytest.fixture()
def closed_port() -> Iterator[int]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield sock.getsockname()[1]


@pytest.fixture()
def silent_port() -> Iterator[int]:
    """An engine that accepts the connection but is too busy to answer."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


def _backend(port: int) -> OpenAICompatibleBackend:
    return OpenAICompatibleBackend("engine", "fast", f"http://127.0.0.1:{port}")


def test_closed_engine_is_reported_quickly(closed_port: int) -> None:
    started = time.perf_counter()
    assert asyncio.run(_backend(closed_port).health()) is False
    assert asyncio.run(_backend(closed_port).list_models()) == []
    # Windows retries a refused connection for about two seconds.
    assert time.perf_counter() - started < 1.8


def test_busy_engine_is_not_reported_as_closed(silent_port: int, closed_port: int) -> None:
    assert asyncio.run(_backend(silent_port).health()) is True
    assert telemetry._http_json("127.0.0.1", silent_port, "GET", "/api/tags", timeout=0.2)[3] == telemetry.ENGINE_BUSY
    assert telemetry._http_json("127.0.0.1", closed_port, "GET", "/api/tags", timeout=0.2)[3] != telemetry.ENGINE_BUSY


def test_busy_engines_are_online_in_telemetry() -> None:
    status = telemetry.get_backends_status(http_json_fn=lambda *_a, **_k: (False, 0, None, telemetry.ENGINE_BUSY))
    assert [status[name]["online"] for name in ("ollama", "heavyMoe", "lmstudio", "llamacpp")] == [True] * 4


def _coordinator(monkeypatch: pytest.MonkeyPatch, state: dict[str, bool]) -> tuple[GatewayEngineCoordinator, list[str]]:
    coord = GatewayEngineCoordinator()
    asked: list[str] = []
    for backend in (coord.ollama, coord.colibri, coord.lmstudio, coord.llamacpp):

        async def health(name: str = backend.name) -> bool:
            asked.append(name)
            return state.get(name, False)

        monkeypatch.setattr(backend, "health", health)
    return coord, asked


def test_positive_status_is_reused_for_a_few_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    coord, asked = _coordinator(monkeypatch, {"ollama": True})

    async def twice() -> None:
        assert await coord.ensure_tier("fast") is False
        first = len(asked)
        assert await coord.ensure_tier("fast") is False
        assert len(asked) == first

    asyncio.run(twice())


def test_stopped_and_started_engines_are_noticed_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"ollama": True}
    coord, _ = _coordinator(monkeypatch, state)

    async def switch_by_hand() -> None:
        await coord.ensure_tier("fast")
        state.update(ollama=False, colibri=True)
        # A remembered answer never causes a refusal: it is checked again first.
        assert await coord.ensure_tier("heavy") is False

    asyncio.run(switch_by_hand())
