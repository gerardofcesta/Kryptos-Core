"""Translate chat requests between the OpenAI format and Ollama's own `/api/chat`.

Ollama ignores `num_ctx` on `/v1/chat/completions`: the model is loaded with another context, and a long prompt is cut
without a word. `/api/chat` honours it.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

_OPTIONS = {
    "temperature": "temperature",
    "top_p": "top_p",
    "seed": "seed",
    "stop": "stop",
    "frequency_penalty": "frequency_penalty",
    "presence_penalty": "presence_penalty",
    "max_tokens": "num_predict",
    "max_completion_tokens": "num_predict",
}


class _NotTranslatable(ValueError):
    pass


def _message(message: dict[str, Any], tool_names: dict[str, str]) -> dict[str, Any]:
    native: dict[str, Any] = {"role": message.get("role")}
    content = message.get("content")
    if isinstance(content, list):
        texts, images = [], []
        for part in content:
            kind = part.get("type") if isinstance(part, dict) else None
            if kind == "text":
                texts.append(str(part.get("text") or ""))
                continue
            image = part.get("image_url") if kind == "image_url" else None
            url = image.get("url") if isinstance(image, dict) else image
            head, found, data = str(url or "").partition(";base64,")
            if not found or not head.startswith("data:image/"):
                raise _NotTranslatable(str(kind))
            images.append(data)
        content = "\n".join(texts)
        if images:
            native["images"] = images
    native["content"] = "" if content is None else str(content)
    if thinking := message.get("reasoning") or message.get("reasoning_content"):
        native["thinking"] = thinking
    calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        name = str(function.get("name") or "")
        if call.get("id"):
            tool_names[str(call["id"])] = name
        calls.append({"function": {"name": name, "arguments": arguments}})
    if calls:
        native["tool_calls"] = calls
    if native["role"] == "tool":
        native["tool_name"] = message.get("name") or tool_names.get(str(message.get("tool_call_id")), "")
    return native


def to_native(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return the body for `/api/chat`; None when `/v1` must answer: no context asked, or a request only it can read."""
    options = payload.get("options")
    if not isinstance(options, dict) or not options.get("num_ctx"):
        return None
    if payload.get("logprobs") or (payload.get("n") or 1) != 1:
        return None
    options = dict(options)
    for name, native_name in _OPTIONS.items():
        if payload.get(name) is not None:
            options[native_name] = payload[name]
    if isinstance(options.get("stop"), str):
        options["stop"] = [options["stop"]]
    tool_names: dict[str, str] = {}
    try:
        messages = [_message(message, tool_names) for message in payload.get("messages") or []]
    except (_NotTranslatable, ValueError, AttributeError):
        return None
    body: dict[str, Any] = {"model": payload.get("model"), "messages": messages, "options": options}
    wanted = payload.get("response_format") or {}
    if wanted.get("type") == "json_object":
        body["format"] = "json"
    elif wanted.get("type") == "json_schema":
        body["format"] = (wanted.get("json_schema") or {}).get("schema") or "json"
    for name in ("tools", "keep_alive", "think"):
        if payload.get(name) is not None:
            body[name] = payload[name]
    if effort := payload.get("reasoning_effort"):
        body["think"] = False if effort == "none" else effort
    return body


def native_error(status: int, data: Any) -> dict[str, Any]:
    """Return an Ollama error in the OpenAI shape."""
    error = data.get("error") if isinstance(data, dict) else data
    if isinstance(error, dict):
        return {"error": error}
    kind = {400: "invalid_request_error", 404: "not_found_error"}.get(status, "api_error")
    return {"error": {"message": str(error or f"HTTP {status}"), "type": kind, "param": None, "code": None}}


class NativeAnswer:
    """One answer of `/api/chat`, returned in the OpenAI format."""

    def __init__(self, model: Any, *, usage: bool = False) -> None:
        self._head = {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "created": int(time.time()), "model": model}
        self._usage = usage
        self._calls = 0
        self._first = True

    def _tool_calls(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        calls = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            calls.append(
                {
                    "index": self._calls,
                    "id": call.get("id") or f"call_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {
                        "name": function.get("name"),
                        "arguments": json.dumps(function.get("arguments") or {}, ensure_ascii=False),
                    },
                }
            )
            self._calls += 1
        return calls

    def _finish(self, data: dict[str, Any]) -> str:
        return "tool_calls" if self._calls else ("length" if data.get("done_reason") == "length" else "stop")

    @staticmethod
    def _counted(data: dict[str, Any]) -> dict[str, int]:
        read, written = int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0)
        return {"prompt_tokens": read, "completion_tokens": written, "total_tokens": read + written}

    def whole(self, data: dict[str, Any]) -> dict[str, Any]:
        """Translate an answer that is not streamed."""
        said = data.get("message") or {}
        message: dict[str, Any] = {"role": "assistant", "content": said.get("content") or ""}
        if said.get("thinking"):
            message["reasoning"] = said["thinking"]
        if calls := self._tool_calls(said):
            message["tool_calls"] = calls
        choice = {"index": 0, "message": message, "finish_reason": self._finish(data)}
        return {**self._head, "object": "chat.completion", "choices": [choice], "usage": self._counted(data)}

    def _event(self, choices: list[dict[str, Any]], **more: Any) -> bytes:
        chunk = {**self._head, "object": "chat.completion.chunk", "choices": choices, **more}
        return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode()

    def part(self, data: dict[str, Any]) -> bytes:
        """Translate one line of a streamed answer; the last one also closes the stream."""
        said = data.get("message") or {}
        delta: dict[str, Any] = {"role": "assistant"} if self._first else {}
        if said.get("content") or self._first:
            delta["content"] = said.get("content") or ""
        if said.get("thinking"):
            delta["reasoning"] = said["thinking"]
        if calls := self._tool_calls(said):
            delta["tool_calls"] = calls
        self._first = False
        done = bool(data.get("done"))
        if not delta and not done:
            return b""
        out = self._event([{"index": 0, "delta": delta, "finish_reason": self._finish(data) if done else None}])
        if done:
            if self._usage:
                out += self._event([], usage=self._counted(data))
            out += b"data: [DONE]\n\n"
        return out
