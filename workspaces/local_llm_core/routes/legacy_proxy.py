"""Legacy UI proxy routes (`/api/ollama/*`, `/api/heavy/*`, `/api/chat`, etc.) using httpx."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..cloud_guard import CLOUD_MODEL_CODE, local_entries, refuse_cloud_model
from ..config import HEAVY_BASE, OLLAMA_BASE
from ..engine.backends import build_loopback_async_client
from ..placeholders import mask_request
from ..services.ledger import BudgetExceededError, get_cost_ledger, parse_token_limit
from ..services.usage import StreamUsage, estimate_prompt_tokens
from .cancellation import ClientDisconnectedError, until_disconnected
from .stream_lines import LineSplitter, parse_event
from .stream_restore import StreamRestorer

router = APIRouter(tags=["legacy-proxy"])

_OLLAMA_GET_MAP: dict[str, str] = {
    "/api/ollama/tags": "/api/tags",
    "/api/ollama/ps": "/api/ps",
    "/api/ollama/version": "/api/version",
    "/api/tags": "/api/tags",
    "/api/ps": "/api/ps",
    "/api/version": "/api/version",
}

_HEAVY_GET_MAP: dict[str, str] = {
    "/api/heavy/health": "/health",
    "/api/heavy/models": "/v1/models",
}

_OLLAMA_POST_MAP: dict[str, str] = {
    "/api/ollama/chat": "/api/chat",
    "/api/ollama/generate": "/api/generate",
    "/api/ollama/show": "/api/show",
    "/api/chat": "/api/chat",
    "/api/generate": "/api/generate",
    "/api/show": "/api/show",
}


def _estimate_prompt(sent: dict[str, Any]) -> int:
    messages = sent.get("messages")
    if not isinstance(messages, list):
        messages = [{"content": sent.get("prompt")}]
    return estimate_prompt_tokens([m for m in messages if isinstance(m, dict)])


async def _proxy_get(base_url: str, upstream_path: str, label: str) -> Response:
    try:
        async with build_loopback_async_client(base_url, timeout=5.0) as client:
            resp = await client.get(upstream_path, headers={"Accept": "application/json"})
            if resp.status_code >= 400:
                try:
                    err_obj = resp.json()
                    if isinstance(err_obj, dict) and "error" in err_obj:
                        return JSONResponse(status_code=resp.status_code, content=err_obj)
                except ValueError:
                    pass
                return JSONResponse(
                    status_code=resp.status_code,
                    content={"error": resp.text or f"HTTP {resp.status_code}"},
                )
            if upstream_path == "/api/tags":
                return JSONResponse(content={"models": local_entries(resp.json())})
            ctype = resp.headers.get("content-type") or "application/json; charset=utf-8"
            return Response(content=resp.content, status_code=resp.status_code, media_type=ctype)
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"error": f"{label} cannot be reached at {base_url}: {exc}"},
        )


async def _proxy_post_stream(
    request: Request,
    base_url: str,
    upstream_path: str,
    label: str,
    default_ctype: str,
) -> Response:
    body = await request.body()
    if not body.strip():
        body = b"{}"

    resp_headers = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
    }
    try:
        sent = json.loads(body)
    except ValueError:
        sent = None
    if not isinstance(sent, dict):
        return JSONResponse(status_code=400, content={"error": "Request body must be a JSON object."})
    sent, firewall = await mask_request(request.headers, sent, keep=("model", "name"))
    if firewall:
        body = json.dumps(sent, ensure_ascii=False).encode("utf-8")

    ledger = get_cost_ledger()
    app_id = request.headers.get("x-app-id")
    workflow_id = request.headers.get("x-workflow-id")
    calls_model = upstream_path != "/api/show"
    if calls_model:
        try:
            ledger.check_budget(app_id, workflow_id, parse_token_limit(request.headers.get("x-budget-max-tokens")))
        except BudgetExceededError as exc:
            return JSONResponse(status_code=429, content={"error": exc.detail, "code": "budget_exceeded"})
        if upstream_path in ("/api/chat", "/api/generate"):
            model = sent.get("model") or sent.get("name")
            if reason := await asyncio.to_thread(refuse_cloud_model, base_url, model):
                return JSONResponse(status_code=403, content={"error": reason, "code": CLOUD_MODEL_CODE})

    client = build_loopback_async_client(base_url, timeout=600.0)
    try:
        req = client.build_request(
            "POST",
            upstream_path,
            content=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream, application/x-ndjson, application/json",
            },
        )
        resp = await until_disconnected(request, client.send(req, stream=True))
    except ClientDisconnectedError:
        await client.aclose()
        raise
    except Exception as exc:
        await client.aclose()
        return JSONResponse(
            status_code=503,
            content={"error": f"Communication error with {label} at {base_url}: {exc}"},
        )

    if resp.status_code >= 400:
        try:
            err_raw = await resp.aread()
            err_txt = err_raw.decode("utf-8", errors="replace")
        finally:
            await resp.aclose()
            await client.aclose()
        try:
            err_obj = json.loads(err_txt)
            if isinstance(err_obj, dict) and "error" in err_obj:
                err_val: Any = err_obj["error"]
                if isinstance(err_val, dict) and "message" in err_val:
                    return JSONResponse(
                        status_code=resp.status_code, content={"error": str(err_val["message"])}
                    )
                return JSONResponse(status_code=resp.status_code, content={"error": err_val})
        except ValueError:
            pass
        return JSONResponse(
            status_code=resp.status_code,
            content={"error": err_txt or f"{label} HTTP {resp.status_code}"},
        )

    upstream_ctype = resp.headers.get("content-type") or default_ctype

    splitter = LineSplitter()
    usage = StreamUsage()
    restorer = StreamRestorer(firewall) if firewall and firewall.restore else None

    def read(lines: list[bytes]) -> bytes:
        for line in lines:
            if event := parse_event(line):
                usage.read(event)
        return b"".join(map(restorer.read, lines) if restorer else lines)

    async def stream_iter() -> AsyncIterator[bytes]:
        try:
            async for chunk in resp.aiter_bytes():
                if lines := splitter.feed(chunk):
                    yield read(lines)
            if rest := splitter.rest():
                yield read([rest])
            if restorer and (held := restorer.finish()):
                yield held
            usage.finished = True
        except Exception as exc:
            if restorer and (held := restorer.finish()):
                yield held
            err_msg = f"Communication error with {label} at {base_url}: {exc}"
            if "text/event-stream" in upstream_ctype.lower():
                payload = (
                    f"data: {json.dumps({'error': err_msg}, ensure_ascii=False)}\n\n"
                    "data: [DONE]\n\n"
                )
            else:
                payload = json.dumps({"error": err_msg}, ensure_ascii=False) + "\n"
            yield payload.encode("utf-8")
        finally:
            if calls_model and (used := usage.totals(_estimate_prompt(sent))):
                ledger.record_usage(
                    app_id,
                    workflow_id,
                    model_alias=str(sent.get("model") or sent.get("name") or "unknown"),
                    prompt_tokens=used[0],
                    completion_tokens=used[1],
                )
            await resp.aclose()
            await client.aclose()

    streaming = sent.get("stream") is not False
    if firewall:
        if not streaming:
            whole = b"".join([chunk async for chunk in stream_iter()])
            return Response(whole, resp.status_code, resp_headers | firewall.headers(), upstream_ctype)
        resp_headers |= firewall.headers(streaming=True)
    return StreamingResponse(
        stream_iter(),
        status_code=resp.status_code,
        media_type=upstream_ctype,
        headers=resp_headers,
    )


for _route_path, _upstream in _OLLAMA_GET_MAP.items():

    def _make_ollama_get(up: str = _upstream):
        async def _handler() -> Response:
            return await _proxy_get(OLLAMA_BASE, up, "Local Ollama")

        return _handler

    router.add_api_route(_route_path, _make_ollama_get(), methods=["GET"])


for _route_path, _upstream in _HEAVY_GET_MAP.items():

    def _make_heavy_get(up: str = _upstream):
        async def _handler() -> Response:
            return await _proxy_get(HEAVY_BASE, up, "Heavy MoE Colibri")

        return _handler

    router.add_api_route(_route_path, _make_heavy_get(), methods=["GET"])


for _route_path, _upstream in _OLLAMA_POST_MAP.items():

    def _make_ollama_post(up: str = _upstream):
        async def _handler(request: Request) -> Response:
            return await _proxy_post_stream(
                request,
                OLLAMA_BASE,
                up,
                "Local Ollama",
                "application/x-ndjson; charset=utf-8",
            )

        return _handler

    router.add_api_route(_route_path, _make_ollama_post(), methods=["POST"])


@router.post("/api/heavy/chat/completions")
async def proxy_heavy_chat(request: Request) -> Response:
    """Proxy SSE chat completions to local Heavy MoE Colibri server."""
    return await _proxy_post_stream(
        request,
        HEAVY_BASE,
        "/v1/chat/completions",
        "Heavy MoE Colibri",
        "text/event-stream; charset=utf-8",
    )
