"""Ollama honours the chosen context only on its own `/api/chat`: the translation must lose nothing."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from workspaces.local_llm_core.engine.backends import EngineHTTPError
from workspaces.local_llm_core.engine.backends.ollama import OllamaBackend
from workspaces.local_llm_core.engine.backends.ollama_chat import to_native

ASK = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "options": {"num_ctx": 8192}}


def _backend(monkeypatch: pytest.MonkeyPatch, answer: Callable[[httpx.Request], httpx.Response]) -> OllamaBackend:
    backend = OllamaBackend("http://127.0.0.1:11434")

    async def allowed(payload: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(backend, "_refusal", allowed)
    monkeypatch.setattr(
        backend,
        "_client",
        lambda timeout=None: httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url=backend.base_url),
    )
    return backend


def _stream(backend: OllamaBackend, payload: dict[str, Any]) -> list[Any]:
    async def read() -> bytes:
        return b"".join([part async for part in backend.chat_completions_stream(payload)])

    lines = [line.removeprefix("data: ") for line in asyncio.run(read()).decode().split("\n\n") if line]
    return [line if line == "[DONE]" else json.loads(line) for line in lines]


def _lines(*parts: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, content="".join(json.dumps(part) + "\n" for part in parts).encode())


def test_every_choice_of_the_caller_arrives() -> None:
    schema = {"type": "object"}
    body = to_native(
        {
            **ASK,
            "temperature": 0,
            "top_p": 0.5,
            "seed": 7,
            "max_tokens": 9,
            "stop": "END",
            "response_format": {"type": "json_schema", "json_schema": {"schema": schema}},
            "tools": [{"type": "function"}],
            "reasoning_effort": "none",
        }
    )
    assert body is not None
    assert body["options"] == {
        "num_ctx": 8192, "temperature": 0, "top_p": 0.5, "seed": 7, "num_predict": 9, "stop": ["END"],
    }  # fmt: skip
    assert (body["format"], body["tools"], body["think"]) == (schema, [{"type": "function"}], False)


def test_images_and_tool_answers_are_translated() -> None:
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    call = {"id": "c1", "type": "function", "function": {"name": "weather", "arguments": '{"city": "Rome"}'}}
    body = to_native(
        {
            **ASK,
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "what is it?"}, picture]},
                {"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "tool", "tool_call_id": "c1", "content": "sunny"},
            ],
        }
    )
    assert body is not None
    assert body["messages"] == [
        {"role": "user", "content": "what is it?", "images": ["QUJD"]},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "weather", "arguments": {"city": "Rome"}}}]},
        {"role": "tool", "content": "sunny", "tool_name": "weather"},
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"options": None},
        {"logprobs": True},
        {"n": 2},
        {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]},
        {"messages": [{"role": "assistant", "tool_calls": [{"function": {"name": "f", "arguments": "{broken"}}]}]},
    ],
)
def test_what_cannot_be_translated_stays_on_v1(change: dict[str, Any]) -> None:
    assert to_native({**ASK, **change}) is None


def test_a_whole_answer_has_the_openai_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        said = {"role": "assistant", "content": "yes", "thinking": "hmm"}
        return httpx.Response(
            200, json={"message": said, "done": True, "done_reason": "length", "prompt_eval_count": 3, "eval_count": 2}
        )

    status, data = asyncio.run(_backend(monkeypatch, answer).chat_completions(ASK))
    assert (status, seen[0].url.path, json.loads(seen[0].content)["stream"]) == (200, "/api/chat", False)
    assert data["choices"][0]["message"] == {"role": "assistant", "content": "yes", "reasoning": "hmm"}
    assert data["choices"][0]["finish_reason"] == "length"
    assert data["usage"] == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}


@pytest.mark.parametrize("usage", [True, False])
def test_a_stream_has_the_openai_shape(monkeypatch: pytest.MonkeyPatch, usage: bool) -> None:
    call = {"function": {"name": "weather", "arguments": {"city": "Rome"}}}
    backend = _backend(
        monkeypatch,
        lambda _: _lines(
            {"message": {"content": "", "thinking": "hmm"}},
            {"message": {"content": "sì"}},
            {"message": {"content": "", "tool_calls": [call]}},
            {"message": {"content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 3, "eval_count": 2},
        ),
    )
    events = _stream(backend, {**ASK, "stream_options": {"include_usage": usage}})
    deltas = [event["choices"][0]["delta"] for event in events[:4]]
    assert deltas[0] == {"role": "assistant", "content": "", "reasoning": "hmm"}
    assert deltas[1] == {"content": "sì"}
    assert json.loads(deltas[2]["tool_calls"][0]["function"]["arguments"]) == {"city": "Rome"}
    assert events[3]["choices"][0]["finish_reason"] == "tool_calls"
    assert events[-1] == "[DONE]"
    assert [event["usage"]["total_tokens"] for event in events[4:-1]] == ([5] if usage else [])


def test_errors_keep_their_status_and_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    missing = _backend(monkeypatch, lambda _: httpx.Response(404, json={"error": "model 'm' not found"}))
    status, data = asyncio.run(missing.chat_completions(ASK))
    assert (status, data["error"]["message"], data["error"]["type"]) == (404, "model 'm' not found", "not_found_error")
    with pytest.raises(EngineHTTPError) as refused:
        _stream(missing, ASK)
    assert (refused.value.status_code, str(refused.value)) == (404, "model 'm' not found")

    broken = _backend(monkeypatch, lambda _: _lines({"message": {"content": "a"}}, {"error": "out of memory"}))
    with pytest.raises(EngineHTTPError, match="out of memory"):
        _stream(broken, ASK)
