"""Base OpenAI-compatible loopback backend implementation using httpx.AsyncClient."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from . import PROBE_CONNECT_TIMEOUT_SEC, EngineHTTPError, assert_loopback_url, build_loopback_async_client


def _model_ids(resp: httpx.Response) -> list[str] | None:
    """Return the ids of an OpenAI-style model list, or None when the answer is something else."""
    try:
        data = resp.json() if resp.is_success else None
    except ValueError:
        return None
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            return [str(item["id"]) for item in data["data"] if isinstance(item, dict) and item.get("id")]
        if isinstance(data.get("models"), list):
            return [str(m["name"]) for m in data["models"] if isinstance(m, dict) and m.get("name")]
    return None


async def _error_body(resp: httpx.Response) -> dict[str, Any]:
    text = (await resp.aread()).decode("utf-8", errors="replace")
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    return body if isinstance(body, dict) else {"error": {"message": text or f"HTTP {resp.status_code}"}}


class OpenAICompatibleBackend:
    """Shared async loopback backend for OpenAI-compatible servers."""

    def __init__(
        self,
        name: str,
        tier: str,
        base_url: str,
        health_path: str = "/health",
        models_path: str = "/v1/models",
        chat_path: str = "/v1/chat/completions",
        embeddings_path: str = "/v1/embeddings",
        timeout: float = 180.0,
    ) -> None:
        self.name = name
        self.tier = tier
        self.base_url = assert_loopback_url(base_url.rstrip("/"))
        self.health_path = health_path
        self.models_path = models_path
        self.chat_path = chat_path
        self.embeddings_path = embeddings_path
        self.timeout = timeout

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return build_loopback_async_client(self.base_url, timeout=timeout or self.timeout)

    async def _probe(self, path: str, timeout: float) -> httpx.Response:
        async with build_loopback_async_client(self.base_url, timeout, PROBE_CONNECT_TIMEOUT_SEC) as client:
            return await client.get(path, headers={"Accept": "application/json"})

    async def health(self) -> bool:
        try:
            resp = await self._probe(self.health_path, 1.5)
        except httpx.ReadTimeout:
            return True  # It accepted the connection: busy, not closed.
        except httpx.HTTPError:
            return False
        if self.health_path == self.models_path:
            return _model_ids(resp) is not None  # Ports 1234 and 8080 are common: any web page answers 200.
        return resp.is_success

    async def list_models(self) -> list[str]:
        try:
            return _model_ids(await self._probe(self.models_path, 2.0)) or []
        except httpx.HTTPError:
            return []

    async def chat_completions(
        self, payload: dict[str, Any], *, timeout: float | None = None
    ) -> tuple[int, dict[str, Any]]:
        body = dict(payload)
        body["stream"] = False
        async with self._client(timeout=timeout) as client:
            resp = await client.post(
                self.chat_path,
                json=body,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            try:
                parsed = resp.json()
                if not isinstance(parsed, dict):
                    parsed = {"error": {"message": str(parsed), "type": "backend_error"}}
            except ValueError:
                parsed = {"error": {"message": resp.text or f"HTTP {resp.status_code}", "type": "backend_error"}}
            return resp.status_code, parsed

    async def chat_completions_stream(self, payload: dict[str, Any]) -> AsyncIterator[bytes]:
        body = dict(payload)
        body["stream"] = True
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
        async with (
            self._client(timeout=600.0) as client,
            client.stream("POST", self.chat_path, json=body, headers=headers) as resp,
        ):
            if resp.status_code >= 400:
                raise EngineHTTPError(resp.status_code, await _error_body(resp))

            async for chunk in resp.aiter_raw():
                if chunk:
                    yield chunk

    async def embeddings(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        async with self._client(timeout=120.0) as client:
            resp = await client.post(
                self.embeddings_path,
                json=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            try:
                parsed = resp.json()
                if not isinstance(parsed, dict):
                    parsed = {"error": {"message": str(parsed), "type": "backend_error"}}
            except ValueError:
                parsed = {"error": {"message": resp.text or f"HTTP {resp.status_code}", "type": "backend_error"}}
            return resp.status_code, parsed
