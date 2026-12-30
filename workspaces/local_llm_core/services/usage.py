"""Token counts of a request: those reported by the engine, or an estimate from the length of the text."""

from __future__ import annotations

from typing import Any

_CHARS_PER_TOKEN = 4


def _text_length(content: Any) -> int:
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):  # Images and audio are not text: their encoded data says nothing about tokens.
        return sum(len(part["text"]) for part in content if isinstance(part, dict) and isinstance(part.get("text"), str))
    return 0


def estimate_prompt_tokens(messages: list[dict[str, Any]]) -> int:
    return max(1, sum(_text_length(m.get("content")) for m in messages) // _CHARS_PER_TOKEN)


def extract_usage(resp_json: dict[str, Any], messages: list[dict[str, Any]], content_text: str) -> tuple[int, int]:
    """Return prompt and completion tokens of a complete OpenAI-style answer."""
    usage = resp_json.get("usage")
    if isinstance(usage, dict):
        p = usage.get("prompt_tokens")
        c = usage.get("completion_tokens")
        if isinstance(p, int) and isinstance(c, int) and (p > 0 or c > 0):
            return p, c
    return estimate_prompt_tokens(messages), max(1, len(content_text) // _CHARS_PER_TOKEN)


class StreamUsage:
    """Collect the usage of a streamed answer from its events, in OpenAI or Ollama format."""

    def __init__(self) -> None:
        self.finished = False
        self._failed = False
        self._chars = 0
        self._prompt: int | None = None
        self._completion: int | None = None

    def read(self, event: dict[str, Any]) -> None:
        self._failed = self._failed or bool(event.get("error"))
        usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        for value in (usage.get("prompt_tokens"), event.get("prompt_eval_count")):
            if isinstance(value, int):
                self._prompt = value
        for value in (usage.get("completion_tokens"), event.get("eval_count")):
            if isinstance(value, int):
                self._completion = value
        choices = event.get("choices") if isinstance(event.get("choices"), list) else []
        texts = [choice.get("delta") for choice in choices if isinstance(choice, dict)]
        texts += [event.get("message"), {"content": event.get("response")}]
        for text in texts:
            if isinstance(text, dict):
                self._chars += sum(_text_length(text.get(key)) for key in ("content", "reasoning_content", "reasoning", "thinking"))

    def totals(self, prompt_estimate: int) -> tuple[int, int] | None:
        """Return the tokens used, or None when the engine produced nothing before an error or a cancellation."""
        if not self._chars and self._completion is None and (self._failed or not self.finished):
            return None
        completion = self._completion
        if completion is None:
            completion = max(1, self._chars // _CHARS_PER_TOKEN) if self._chars else 0
        return prompt_estimate if self._prompt is None else self._prompt, completion
