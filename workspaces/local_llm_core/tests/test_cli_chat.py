"""Terminal chat: it remembers the conversation and survives a failed answer."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from workspaces.local_llm_core import cli


def _chat(monkeypatch: pytest.MonkeyPatch, lines: list[str], replies: Iterator[httpx.Response]) -> tuple[int, list[list[dict[str, Any]]]]:
    sent: list[list[dict[str, Any]]] = []
    real = httpx.Client

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"])
        return next(replies)

    monkeypatch.setattr(httpx, "Client", lambda **kwargs: real(**kwargs, transport=httpx.MockTransport(answer)))
    monkeypatch.setattr("workspaces.local_llm_core.runtime_state.read_token_for_url", lambda _url: "test-key")
    typed = iter([*lines, "exit"])
    monkeypatch.setattr("builtins.input", lambda *_a: next(typed))
    return cli.main(["chat", "--base-url", "http://127.0.0.1:1"]), sent


def _ok(text: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def test_interactive_chat_sends_the_previous_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    rc, sent = _chat(monkeypatch, ["my name is Anna", "what is my name?"], iter([_ok("hello"), _ok("Anna")]))
    assert rc == 0
    assert [(m["role"], m["content"]) for m in sent[1]] == [
        ("user", "my name is Anna"),
        ("assistant", "hello"),
        ("user", "what is my name?"),
    ]


def test_interactive_chat_continues_after_an_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    failed = httpx.Response(503, json={"error": {"message": "Target tier 'fast' is offline.", "code": "backend_offline"}})
    rc, sent = _chat(monkeypatch, ["first", "second"], iter([failed, _ok("done")]))
    assert rc == 0
    assert [m["content"] for m in sent[1]] == ["second"]
    captured = capsys.readouterr()
    assert captured.err.strip() == "Gateway error (503): Target tier 'fast' is offline."
    assert "done" in captured.out
