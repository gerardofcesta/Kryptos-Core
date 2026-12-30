"""Put masked values back in a streamed answer, where a placeholder can be split between two events."""

from __future__ import annotations

import json
from typing import Any

from ..placeholders import Placeholders
from .stream_lines import parse_event

_Path = tuple[str | int, ...]

# Fields that arrive piece by piece, in OpenAI and Ollama format. Everything else arrives whole.
_PIECEWISE = frozenset(
    {("choices", "delta", name) for name in ("content", "reasoning_content", "reasoning", "thinking", "refusal")}
    | {("message", "content"), ("message", "thinking"), ("response",), ("thinking",)}
    | {("choices", "delta", "tool_calls", "function", "arguments")}
)


def _nest(path: _Path, text: str) -> dict[str, Any]:
    value: Any = text
    for part in reversed(path):
        value = [{**value, "index": part}] if isinstance(part, int) else {part: value}
    return value


class StreamRestorer:
    """Reads an answer line by line and holds back only the end of a text that may be a cut placeholder."""

    def __init__(self, placeholders: Placeholders) -> None:
        self._placeholders = placeholders
        self._held: dict[_Path, str] = {}
        self._frame: dict[str, Any] = {}
        self._sse = True

    def read(self, line: bytes) -> bytes:
        """Return what to send in place of `line`."""
        event = parse_event(line)
        if event is None:
            if line.strip() != b"data: [DONE]":
                return line
            return self.finish() + f": prompt-firewall-restored={self._placeholders.restored}\n\n".encode() + line
        self._sse = line.startswith(b"data:")
        self._frame = {key: event[key] for key in ("id", "object", "created", "model", "created_at") if key in event}
        last = bool(event.get("done")) or bool(event.get("error"))
        restored = self._walk(event, (), last)
        ended = [path for path in self._held if last or self._is_over(event, path)]
        if event.get("done") and not self._sse:
            restored["prompt_firewall_restored"] = self._placeholders.restored
        return self._release(ended) + (line if restored == event else self._encode(restored))

    def finish(self) -> bytes:
        """Return the text still held back: nothing more is coming to complete it."""
        return self._release(list(self._held))

    @staticmethod
    def _is_over(event: dict[str, Any], path: _Path) -> bool:
        choices = event.get("choices")
        return path[0] == "choices" and any(
            isinstance(choice, dict) and choice.get("finish_reason") and choice.get("index", position) == path[1]
            for position, choice in enumerate(choices if isinstance(choices, list) else [])
        )

    def _walk(self, value: Any, path: _Path, last: bool) -> Any:
        if isinstance(value, dict):
            last = last or bool(value.get("finish_reason"))
            return {self._placeholders.restore_text(key): self._walk(item, (*path, key), last) for key, item in value.items()}
        if isinstance(value, list):
            return [
                self._walk(item, (*path, item.get("index", position) if isinstance(item, dict) else position), last)
                for position, item in enumerate(value)
            ]
        if not isinstance(value, str):
            return value
        if tuple(part for part in path if isinstance(part, str)) not in _PIECEWISE:
            return self._placeholders.restore_text(value)
        text = self._held.pop(path, "") + value
        cut = len(text) if last else self._placeholders.cut_point(text)
        if cut < len(text):
            self._held[path] = text[cut:]
        return self._placeholders.restore_text(text[:cut])

    def _release(self, paths: list[_Path]) -> bytes:
        out = b""
        for path in paths:
            event = {**self._frame, **_nest(path, self._held.pop(path))}
            if path[0] == "choices":
                event["choices"][0]["finish_reason"] = None
            else:
                event["done"] = False
            out += self._encode(event) + (b"\n" if self._sse else b"")
        return out

    def _encode(self, event: dict[str, Any]) -> bytes:
        return f"{'data: ' if self._sse else ''}{json.dumps(event, ensure_ascii=False)}\n".encode()
