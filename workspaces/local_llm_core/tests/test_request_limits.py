"""Request bodies are limited before any route reads them, with or without the access key."""

from __future__ import annotations

import asyncio
import json
import pathlib
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import request_limits
from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.config import MAX_DOCUMENT_BYTES, MAX_REQUEST_BODY_BYTES
from workspaces.local_llm_core.request_limits import MAX_JSON_DEPTH, body_limit, is_json_too_deep
from workspaces.local_llm_core.security import GatewaySecurityMiddleware, get_gateway_token

JSON = {"Content-Type": "application/json"}


@pytest.fixture()
def client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    with TestClient(create_app(), base_url="http://127.0.0.1:8787", raise_server_exceptions=False) as test_client:
        yield test_client


def _key() -> dict[str, str]:
    return {"X-Kryptos-Token": get_gateway_token(), **JSON}


def _call(headers: dict[str, str], chunks: list[bytes], path: str = "/api/prompts/save") -> tuple[int, int]:
    """Send `chunks` straight to the middleware; return the status and how many chunks it read."""
    reads = 0
    status = 0

    async def app(scope: Any, receive: Any, send: Any) -> None:
        while (await receive()).get("more_body"):
            pass
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> dict[str, Any]:
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": chunks[reads - 1], "more_body": reads < len(chunks)}

    async def send(message: Any) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]

    raw = {"host": "127.0.0.1:8787", "content-type": "application/json", **headers}
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in raw.items()],
        "server": ("127.0.0.1", 8787),
    }
    asyncio.run(GatewaySecurityMiddleware(app)(scope, receive, send))
    return status, reads


def test_without_a_key_the_body_is_never_read() -> None:
    assert _call({"content-length": "10"}, [b"x" * 10]) == (401, 0)
    assert _call({"transfer-encoding": "chunked"}, [b"x"] * 50, path="/v1/chat/completions") == (401, 0)


def test_code_exchange_accepts_only_a_few_bytes(client: TestClient) -> None:
    res = client.post("/api/auth/browser-session", json={"code": "x" * 5000})
    assert (res.status_code, res.json()["code"]) == (413, "body_too_large")


def test_declared_length_over_the_limit_is_refused_without_reading() -> None:
    auth = {"x-kryptos-token": get_gateway_token()}
    assert _call({**auth, "content-length": str(MAX_REQUEST_BODY_BYTES + 1)}, [b"x"]) == (413, 0)


@pytest.mark.parametrize("length", [{"transfer-encoding": "chunked"}, {"content-length": "10"}])
def test_missing_or_false_length_does_not_bypass_the_limit(length: dict[str, str]) -> None:
    megabyte = b" " * (1024 * 1024)
    limit_mb = MAX_REQUEST_BODY_BYTES // len(megabyte)
    headers = {"x-kryptos-token": get_gateway_token(), **length}
    assert _call(headers, [megabyte] * (limit_mb * 3)) == (413, limit_mb + 1)
    assert _call(headers, [megabyte] * limit_mb) == (200, limit_mb)


def test_largest_allowed_document_fits_as_base64() -> None:
    encoded = (MAX_DOCUMENT_BYTES + 2) // 3 * 4
    for path in ("/api/rag/ingest", "/api/chat/ephemeral-docs"):
        assert body_limit(path) > encoded + 1000


def test_body_reaches_the_route_unchanged(client: TestClient) -> None:
    res = client.post("/api/rag/ingest", headers=_key(), json={"filename": "è.txt", "content": "perché [[[ {"})
    assert res.status_code == 200, res.text
    assert res.json()["filename"] == "è.txt"
    client.post("/api/rag/clear", headers=_key(), json={"mode": "all"})


def test_nested_json_is_refused_on_every_route_with_a_body(client: TestClient) -> None:
    deep = "[" * 100_000 + "]" * 100_000
    for path in ("/mcp", "/api/chat", "/api/code-audit", "/v1/chat/completions", "/api/rag/ingest"):
        res = client.post(path, headers=_key(), content=deep)
        assert (res.status_code, res.json()["code"]) == (400, "json_too_deep"), path


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_other_encodings_cannot_hide_the_nesting(client: TestClient, encoding: str) -> None:
    body = ('["∀",' + "[" * 100_000 + "]" * 100_000 + "]").encode(encoding)
    assert client.post("/mcp", headers=_key(), content=body).status_code == 400


def _nested(depth: int) -> Any:
    value: Any = []
    for i in range(depth - 1):
        value = [value, 1] if i % 2 else {"a": value, "b": [], "c": {}}
    return value


@pytest.mark.parametrize("depth", [1, 50, MAX_JSON_DEPTH - 1, MAX_JSON_DEPTH])
def test_depth_up_to_the_limit_is_accepted(depth: int) -> None:
    assert not is_json_too_deep(json.dumps(_nested(depth)).encode())


@pytest.mark.parametrize("depth", [MAX_JSON_DEPTH + 1, MAX_JSON_DEPTH * 3])
def test_depth_over_the_limit_is_refused(depth: int) -> None:
    assert is_json_too_deep(json.dumps(_nested(depth)).encode())


@pytest.mark.parametrize("depth", [MAX_JSON_DEPTH + 1, MAX_JSON_DEPTH + 50])
def test_depth_is_counted_when_every_level_has_different_siblings(depth: int) -> None:
    value: Any = []
    for i in range(depth - 1):
        value = [value, _nested(i % 90 + 1)]
    assert is_json_too_deep(json.dumps(value).encode())


def test_large_bodies_are_checked_away_from_the_other_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[bool] = []
    monkeypatch.setattr(
        request_limits, "is_json_too_deep", lambda _b: threads.append(threading.current_thread() is main) or False
    )
    main = threading.current_thread()
    asyncio.run(request_limits.check_json_body(b" " * 1024))
    asyncio.run(request_limits.check_json_body(b" " * 1024 * 1024))
    assert threads == [True, False]


def test_brackets_inside_strings_do_not_count() -> None:
    text = '[[{"' * 500 + '\\"' * 3 + "[" * 5000
    assert not is_json_too_deep(json.dumps({"messages": [{"content": text}, {"content": "\\"}] * 60}).encode())


def test_wide_json_is_not_deep() -> None:
    assert not is_json_too_deep(json.dumps([[1, {"a": []}]] * 50_000).encode())
    assert request_limits.MAX_JSON_DEPTH >= 64


@pytest.mark.parametrize(
    "body",
    [
        b"[]" * 200 + b'"\\' * 500_000,
        b"[]" * 200 + b'"' + b"\\" * 1_000_001,
        (b"[" * 99 + b"]" * 99) * 10_000,
    ],
)
def test_checking_the_depth_takes_linear_time(body: bytes) -> None:
    started = time.perf_counter()
    assert not is_json_too_deep(body)
    assert time.perf_counter() - started < 2.0
