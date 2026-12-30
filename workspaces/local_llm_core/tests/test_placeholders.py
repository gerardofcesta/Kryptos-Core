"""Masked values become numbered placeholders, and come back in the answer only when the client asks for it."""

from __future__ import annotations

import json
import pathlib
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import access_keys
from workspaces.local_llm_core.routes import legacy_proxy
from workspaces.local_llm_core.tests.fakes import FakeEngine, chat_body

CHAT = "/v1/chat/completions"
IBAN = "IT60X0542811101000000123456"
SPACED = "IT60 X054 2811 1010 0000 0123 456"
OTHER_IBAN = "DE89370400440532013000"
EMAIL = "mario.rossi@example.com"
TOKEN = "sk-" + "a1B2" * 8
PROGRAM_KEY = "kryptos_" + "a1B2" * 10 + "a1B"
MASK = {"X-Prompt-Firewall": "true"}
RESTORE = {**MASK, "X-Prompt-Firewall-Restore": "true"}


def _answer(engine: FakeEngine, text: str, **message: Any) -> None:
    engine.reply = {"choices": [{"index": 0, "message": {"role": "assistant", "content": text, **message}, "finish_reason": "stop"}]}


def _event(delta: dict[str, Any], finish: str | None = None, index: int = 0) -> str:
    return "data: " + json.dumps({"id": "x", "choices": [{"index": index, "delta": delta, "finish_reason": finish}]}) + "\n\n"


def _streamed(text: str, *path: Any) -> str:
    """Join one streamed field the way a client does."""
    out = ""
    for line in text.splitlines():
        if line.startswith("data: {"):
            for choice in json.loads(line[6:]).get("choices", []):
                value: Any = choice["delta"]
                for key in path:
                    value = value.get(key) if isinstance(value, dict) else next((v for v in value or [] if v["index"] == key), None)
                out += value or ""
    return out


def test_the_model_sees_stable_numbers(client: TestClient, engine: FakeEngine) -> None:
    text = f"{IBAN}, {OTHER_IBAN}, {SPACED}, {IBAN.lower()}, {EMAIL}, {EMAIL.upper()}, {TOKEN}"
    res = client.post(CHAT, json=chat_body(text), headers=MASK)
    assert engine.sent[0]["messages"][0]["content"] == (
        "[IBAN_1], [IBAN_2], [IBAN_1], [IBAN_1], [EMAIL_1], [EMAIL_1], [REDACTED:API_TOKEN]"
    )
    assert res.headers["X-Prompt-Firewall-Redactions"] == "7"


@pytest.mark.parametrize("headers", [MASK, {**MASK, "X-Prompt-Firewall-Restore": "maybe"}])
def test_without_the_header_the_placeholders_stay(client: TestClient, engine: FakeEngine, headers: dict[str, str]) -> None:
    _answer(engine, "Paid to [IBAN_1]")
    res = client.post(CHAT, json=chat_body(IBAN), headers=headers)
    assert res.json()["choices"][0]["message"]["content"] == "Paid to [IBAN_1]"
    assert "X-Prompt-Firewall-Restored" not in res.headers


def test_a_new_turn_uses_the_same_numbers(client: TestClient, engine: FakeEngine) -> None:
    history = [
        {"role": "user", "content": f"pay {IBAN}"},
        {"role": "assistant", "content": "Paid to [IBAN_1]"},
        {"role": "user", "content": "to which one?"},
    ]
    client.post(CHAT, json={"model": "m", "messages": history}, headers=MASK)
    assert engine.sent[0]["messages"][0]["content"] == "pay [IBAN_1]"


@pytest.mark.parametrize("model", ["m", "auto"])
def test_values_come_back(client: TestClient, engine: FakeEngine, model: str) -> None:
    arguments = json.dumps({"to": "[IBAN_1]", "mail": "[EMAIL_1]"})
    call = {"id": "1", "type": "function", "function": {"name": "pay", "arguments": arguments}}
    _answer(engine, "Paid to [IBAN_1] and [IBAN_1]", tool_calls=[call], reasoning_content="use [IBAN_1]")
    res = client.post(CHAT, json=chat_body(f"{SPACED} {EMAIL}", model=model), headers=RESTORE)
    message = res.json()["choices"][0]["message"]
    assert message["content"] == f"Paid to {SPACED} and {SPACED}"
    assert message["reasoning_content"] == f"use {SPACED}"
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {"to": SPACED, "mail": EMAIL}
    assert res.headers["X-Prompt-Firewall-Restored"] == "5"


def test_a_value_split_by_a_line_break_does_not_break_json(client: TestClient, engine: FakeEngine) -> None:
    _answer(engine, '{"iban": "[IBAN_1]"}')
    res = client.post(CHAT, json=chat_body("IT60X05428\n11101000000123456"), headers=RESTORE)
    assert json.loads(res.json()["choices"][0]["message"]["content"]) == {"iban": "IT60X05428 11101000000123456"}


def test_keys_never_come_back(client: TestClient, engine: FakeEngine) -> None:
    pem = "-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
    guesses = "[REDACTED:API_TOKEN] [API_TOKEN_1] [REDACTED:PRIVATE_KEY] [PRIVATE_KEY_1]"
    _answer(engine, guesses)
    res = client.post(CHAT, json=chat_body(f"{TOKEN} {PROGRAM_KEY} {pem}"), headers=RESTORE)
    assert PROGRAM_KEY not in str(engine.sent)
    assert res.json()["choices"][0]["message"]["content"] == guesses
    assert res.headers["X-Prompt-Firewall-Restored"] == "0"


def test_placeholders_written_by_others_are_left_alone(client: TestClient, engine: FakeEngine) -> None:
    _answer(engine, "[IBAN_1] [IBAN_2] [IBAN_3] [IBAN_9] [iban_2] [EMAIL_1]")
    body = chat_body(f"The form says [IBAN_1]. Mine is {IBAN}.")
    body["tools"] = [{"type": "function", "function": {"name": "f", "description": "like [IBAN_3]"}}]
    res = client.post(CHAT, json=body, headers=RESTORE)
    assert engine.sent[0]["messages"][0]["content"] == "The form says [IBAN_1]. Mine is [IBAN_2]."
    assert res.json()["choices"][0]["message"]["content"] == f"[IBAN_1] {IBAN} [IBAN_3] [IBAN_9] [iban_2] [EMAIL_1]"


def test_a_connected_program_gets_back_only_what_it_sent(
    client: TestClient, engine: FakeEngine, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1")
    del client.headers["X-Kryptos-Token"]
    restore = {"X-Prompt-Firewall-Restore": "true"}
    one, two = ({"Authorization": f"Bearer {access_keys.create_key(name, ['chat', 'tools'])[1]}", **restore} for name in ("a", "b"))
    _answer(engine, "[IBAN_1] [IBAN_2]")
    assert client.post(CHAT, json=chat_body(IBAN), headers=one).json()["choices"][0]["message"]["content"] == f"{IBAN} [IBAN_2]"
    assert client.post(CHAT, json=chat_body("hello"), headers=two).json()["choices"][0]["message"]["content"] == "[IBAN_1] [IBAN_2]"
    params = {"name": "local_chat", "arguments": {"prompt": "hello", "model": "m"}}
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    assert "[IBAN_1] [IBAN_2]" in client.post("/mcp", json=message, headers=two).text


def test_requests_do_not_share_values(client: TestClient, engine: FakeEngine) -> None:
    _answer(engine, "[IBAN_1]")
    client.post(CHAT, json=chat_body(IBAN), headers=RESTORE)
    res = client.post(CHAT, json=chat_body("hello"), headers=RESTORE)
    assert res.json()["choices"][0]["message"]["content"] == "[IBAN_1]"


@pytest.mark.parametrize("size", [1, 2, 3, 5, 8, 100])
def test_values_come_back_in_a_stream_however_it_is_split(client: TestClient, engine: FakeEngine, size: int) -> None:
    answer = "a [b] [IBAN_1][EMAIL_1] [IBAN_12] [IBAN_ [IBAN_1] ["
    arguments = json.dumps({"to": "[IBAN_1]", "list": ["[EMAIL_1]"]})

    def split(text: str) -> list[str]:
        return [text[i : i + size] for i in range(0, len(text), size)]

    events = [_event({"reasoning_content": piece}) for piece in split("think [IBAN_1]")]
    events += [_event({"content": piece}) for piece in split(answer)]
    events += [_event({"tool_calls": [{"index": 1, "function": {"arguments": piece}}]}) for piece in split(arguments)]
    events += [_event({}, "stop"), "data: [DONE]\n\n"]
    raw = "".join(events).encode()
    engine.chunks = [raw[i : i + 37] for i in range(0, len(raw), 37)]
    res = client.post(CHAT, json=chat_body(f"{IBAN} {EMAIL}", stream=True), headers=RESTORE)
    assert _streamed(res.text, "content") == f"a [b] {IBAN}{EMAIL} [IBAN_12] [IBAN_ {IBAN} ["
    assert _streamed(res.text, "reasoning_content") == f"think {IBAN}"
    assert json.loads(_streamed(res.text, "tool_calls", 1, "function", "arguments")) == {"to": IBAN, "list": [EMAIL]}
    assert ": prompt-firewall-restored=6\n\ndata: [DONE]" in res.text
    assert res.text.index('"["') < res.text.index('"finish_reason": "stop"')


def test_choices_are_kept_apart(client: TestClient, engine: FakeEngine) -> None:
    parts = [("[IBA", 0), ("[EMA", 1), ("N_1]", 0), ("IL_1]", 1)]
    engine.chunks = ["".join(_event({"content": text}, index=i) for text, i in parts).encode()]
    text = client.post(CHAT, json=chat_body(f"{IBAN} {EMAIL}", stream=True), headers=RESTORE).text
    assert text.index(IBAN) < text.index(EMAIL)


@pytest.mark.parametrize("ending", [b"", b'data: {"error":{"message":"x"}}\n\n'])
def test_text_held_back_is_not_lost_when_the_stream_stops(client: TestClient, engine: FakeEngine, ending: bytes) -> None:
    engine.chunks = [_event({"content": "see [IBAN"}).encode(), ending]
    res = client.post(CHAT, json=chat_body(IBAN, stream=True), headers=RESTORE)
    assert _streamed(res.text, "content") == "see [IBAN"


def test_a_stream_without_the_header_is_not_changed(client: TestClient, engine: FakeEngine) -> None:
    raw = _event({"content": "[IBAN_1]"}).encode()
    engine.chunks = [raw]
    assert raw in client.post(CHAT, json=chat_body(IBAN, stream=True), headers=MASK).content


@pytest.fixture()
def native(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """The chunks that the Ollama-style routes receive from the engine."""
    chunks: list[bytes] = []

    async def body() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    async def send(self: httpx.AsyncClient, request: httpx.Request, **_: Any) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/x-ndjson"}, content=body(), request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(legacy_proxy, "refuse_cloud_model", lambda *_: None)
    return chunks


def test_ollama_style_stream(client: TestClient, native: list[bytes]) -> None:
    call = {"function": {"name": "f", "arguments": {"to": "[IBAN_1]", "content": "["}}}
    messages = [{"content": "to [IB"}, {"content": "AN_1] ["}, {"content": "", "tool_calls": [call]}]
    lines = [{"model": "m", "message": m, "done": False} for m in messages] + [{"message": {"content": ""}, "done": True}]
    native += [json.dumps(line).encode() + b"\n" for line in lines]
    res = client.post("/api/chat", json=chat_body(IBAN), headers=RESTORE)
    events = [json.loads(line) for line in res.text.splitlines()]
    assert "".join(e["message"].get("content") or "" for e in events) == f"to {IBAN} ["
    calls = [c for e in events for c in e["message"].get("tool_calls") or []]
    assert calls == [{"function": {"name": "f", "arguments": {"to": IBAN, "content": "["}}}]
    assert (events[-1]["done"], events[-1]["prompt_firewall_restored"]) == (True, 2)


def test_ollama_style_answer_without_streaming(client: TestClient, native: list[bytes]) -> None:
    native.append(json.dumps({"response": "to [IBAN_1]", "done": True}).encode())
    res = client.post("/api/generate", json={"model": "m", "prompt": IBAN, "stream": False}, headers=RESTORE)
    assert res.json()["response"] == f"to {IBAN}"
    assert res.headers["X-Prompt-Firewall-Restored"] == "1"


def test_mcp_chat(client: TestClient, engine: FakeEngine) -> None:
    _answer(engine, "to [IBAN_1]")
    params = {"name": "local_chat", "arguments": {"prompt": f"pay {IBAN}", "model": "m"}}
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    assert IBAN not in client.post("/mcp", json=message, headers=MASK).text
    res = client.post("/mcp", json=message, headers=RESTORE)
    assert engine.sent[-1]["messages"][-1]["content"] == "pay [IBAN_1]"
    assert f"to {IBAN}" in res.text
    assert res.headers["X-Prompt-Firewall-Restored"] == "1"


def test_embeddings_do_not_depend_on_the_order(client: TestClient, engine: FakeEngine) -> None:
    client.post("/v1/embeddings", json={"model": "nomic-embed-text", "input": [IBAN, OTHER_IBAN]}, headers=RESTORE)
    assert engine.sent[0]["input"] == ["[REDACTED:IBAN]", "[REDACTED:IBAN]"]
