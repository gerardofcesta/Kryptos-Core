"""The speed is that of writing, not of loading, and a line cut in two is still a line."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.routes import benchmark
from workspaces.local_llm_core.services import tuning_advisor

IBAN = "IT60X0542811101000000123456"
Stream = Callable[[dict[str, Any]], AsyncIterator[bytes]]


def _line(delta: dict[str, str], **extra: Any) -> bytes:
    return b"data: " + json.dumps({"choices": [{"delta": delta}], **extra}).encode() + b"\n\n"


@pytest.fixture
def run() -> Iterator[Callable[..., dict[str, Any]]]:
    app = FastAPI()
    app.include_router(benchmark.router)
    coord = get_gateway_coordinator()

    def call(stream: Stream, **body: Any) -> dict[str, Any]:
        with (
            mock.patch.object(coord, "ensure_tier", new=mock.AsyncMock(return_value=False)),
            mock.patch.object(coord.ollama, "health", new=mock.AsyncMock(return_value=True)),
            mock.patch.object(coord.ollama, "list_models", new=mock.AsyncMock(return_value=[])),
            mock.patch.object(coord.ollama, "chat_completions_stream", side_effect=stream),
        ):
            return TestClient(app).post("/api/benchmark/run", json={"model": "local-fast", **body}).json()

    yield call


def test_loading_time_does_not_lower_the_speed(run: Callable[..., dict[str, Any]]) -> None:
    async def slow_start(_: dict[str, Any]) -> AsyncIterator[bytes]:
        await asyncio.sleep(0.6)
        for number in range(20):
            yield _line({"content": f"w{number} "}, usage={"prompt_tokens": 1, "completion_tokens": number + 1})
            await asyncio.sleep(0.005)

    result = run(slow_start)
    assert result["ttft_ms"] >= 550
    assert result["decode_s"] < result["duration_s"] - 0.5
    assert result["tok_per_sec"] == pytest.approx(19 / result["decode_s"], rel=0.05)


def test_thinking_and_answer_share_the_pace_of_the_model(run: Callable[..., dict[str, Any]]) -> None:
    async def think(_: dict[str, Any]) -> AsyncIterator[bytes]:
        for number in range(20):
            yield _line({"reasoning_content" if number < 10 else "content": "word"})
            await asyncio.sleep(0.005)

    result = run(think)
    assert result["thinking_tok_s"] == result["visible_tok_s"] == result["tok_per_sec"] > 0


def test_answer_in_one_piece_still_has_a_speed(run: Callable[..., dict[str, Any]]) -> None:
    async def one_piece(_: dict[str, Any]) -> AsyncIterator[bytes]:
        await asyncio.sleep(0.05)
        yield _line({"content": "all at once"}, usage={"prompt_tokens": 1, "completion_tokens": 10})

    result = run(one_piece)
    assert result["tok_per_sec"] == pytest.approx(10 / result["duration_s"], rel=0.05)


def test_lines_cut_anywhere_are_put_back_together(run: Callable[..., dict[str, Any]]) -> None:
    async def cut(_: dict[str, Any]) -> AsyncIterator[bytes]:
        whole = b"".join(_line({"content": "perché "}) for _ in range(5)) + b"data: [DONE]"
        for start in range(0, len(whole), 7):
            yield whole[start : start + 7]

    result = run(cut)
    assert (result["ok"], result["visible_tokens"]) == (True, 8)


@pytest.mark.parametrize("enabled", [True, False])
def test_privacy_filter_covers_benchmark_and_advisor(
    run: Callable[..., dict[str, Any]], monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1" if enabled else "0")
    sent: list[dict[str, Any]] = []

    async def stream(payload: dict[str, Any]) -> AsyncIterator[bytes]:
        sent.append(payload)
        yield _line({"content": "ok"})

    async def answer(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        sent.append(payload)
        return 500, {}

    run(stream, prompt=f"Pay {IBAN}")
    ollama = get_gateway_coordinator().ollama
    monkeypatch.setattr(ollama, "health", mock.AsyncMock(return_value=True))
    monkeypatch.setattr(ollama, "chat_completions", answer)
    asyncio.run(tuning_advisor.run_tuning_advisor(question=f"Is it right for {IBAN}?"))
    assert [IBAN in json.dumps(payload) for payload in sent] == [not enabled] * 2
