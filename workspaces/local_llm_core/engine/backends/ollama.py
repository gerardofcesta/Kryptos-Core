"""Ollama loopback backend (`127.0.0.1:11434`)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ...cloud_guard import CLOUD_MODEL_CODE, local_entries, refuse_cloud_model
from ...config import SETTINGS
from . import EngineHTTPError
from ._base import OpenAICompatibleBackend, _error_body
from .ollama_chat import NativeAnswer, native_error, to_native

_NATIVE_CHAT = "/api/chat"


class OllamaBackend(OpenAICompatibleBackend):
    """Async loopback client for local Ollama OpenAI-compatible & native APIs."""

    def __init__(self, base_url: str | None = None) -> None:
        super().__init__(
            name="ollama",
            tier="fast",
            base_url=base_url or SETTINGS.ollama_base,
            health_path="/api/version",
            models_path="/api/tags",
            chat_path="/v1/chat/completions",
            embeddings_path="/v1/embeddings",
            timeout=180.0,
        )

    async def _refusal(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        reason = await asyncio.to_thread(refuse_cloud_model, self.base_url, payload.get("model"))
        if reason is None:
            return None
        return {"error": {"message": reason, "type": "policy_error", "code": CLOUD_MODEL_CODE}}

    async def list_models(self) -> list[str]:
        try:
            resp = await self._probe(self.models_path, 2.0)
            return [str(m["name"]) for m in local_entries(resp.json()) if m.get("name")]
        except (httpx.HTTPError, ValueError):
            return []

    async def chat_completions(
        self, payload: dict[str, Any], *, timeout: float | None = None
    ) -> tuple[int, dict[str, Any]]:
        if refusal := await self._refusal(payload):
            return 403, refusal
        body = to_native(payload)
        if body is None:
            return await super().chat_completions(payload, timeout=timeout)
        async with self._client(timeout=timeout) as client:
            resp = await client.post(_NATIVE_CHAT, json={**body, "stream": False})
            data = await _error_body(resp)
        if resp.status_code < 400 and "message" in data:
            return 200, NativeAnswer(payload.get("model")).whole(data)
        status = resp.status_code if resp.status_code >= 400 else 502
        return status, native_error(status, data)

    async def chat_completions_stream(self, payload: dict[str, Any]) -> AsyncIterator[bytes]:
        if refusal := await self._refusal(payload):
            raise EngineHTTPError(403, refusal)
        body = to_native(payload)
        if body is None:
            async for chunk in super().chat_completions_stream(payload):
                yield chunk
            return
        answer = NativeAnswer(payload.get("model"), usage=bool((payload.get("stream_options") or {}).get("include_usage")))
        async with (
            self._client(timeout=600.0) as client,
            client.stream("POST", _NATIVE_CHAT, json={**body, "stream": True}) as resp,
        ):
            if resp.status_code >= 400:
                raise EngineHTTPError(resp.status_code, native_error(resp.status_code, await _error_body(resp)))
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise EngineHTTPError(502, native_error(502, data))
                if part := answer.part(data):
                    yield part

    async def embeddings(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if refusal := await self._refusal(payload):
            return 403, refusal
        status, data = await super().embeddings(payload)
        if status == 404:
            # Fallback for older Ollama builds exposing `/api/embed` instead of `/v1/embeddings`.
            async with self._client(timeout=120.0) as client:
                resp = await client.post(
                    "/api/embed",
                    json={"model": payload.get("model"), "input": payload.get("input")},
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
                if 200 <= resp.status_code < 300:
                    raw = resp.json()
                    vecs = raw.get("embeddings") or []
                    return 200, {
                        "object": "list",
                        "data": [
                            {"object": "embedding", "index": idx, "embedding": vec}
                            for idx, vec in enumerate(vecs)
                        ],
                        "model": raw.get("model") or payload.get("model"),
                        "usage": {
                            "prompt_tokens": int(raw.get("prompt_eval_count") or 0),
                            "total_tokens": int(raw.get("prompt_eval_count") or 0),
                        },
                    }
                return resp.status_code, {"error": {"message": resp.text, "type": "backend_error"}}
        return status, data
