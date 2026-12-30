"""Stand-ins for the local engines."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any


class FakeEngine:
    """Ollama as the gateway sees it: `sent` records the payloads, the other attributes choose the answer."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.status = 200
        self.reply: dict[str, Any] = {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }
        self.chunks: list[bytes] = [b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n', b"data: [DONE]\n\n"]

    async def answer(self, payload: dict[str, Any], **_: Any) -> tuple[int, dict[str, Any]]:
        self.sent.append(payload)
        return self.status, self.reply

    async def stream(self, payload: dict[str, Any]) -> AsyncIterator[bytes]:
        self.sent.append(payload)
        for chunk in self.chunks:
            yield chunk


def chat_body(text: str = "hi", model: str = "m", **extra: Any) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": text}], **extra}
