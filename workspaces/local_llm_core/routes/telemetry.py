"""Telemetry, system config, registry, SSE stream, and Cost/Token Ledger routes."""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from ..config import HARDWARE_PROFILE_FILE, HEAVY_BASE, LMS_BASE, OLLAMA_BASE, SETTINGS, read_hardware_profile
from ..paths import resolve_app_paths
from ..runtime_state import (
    DEVELOPER_DEFAULT_PORT,
    DEVELOPER_PORT_RANGE,
    get_active_runtime_info,
    load_desktop_settings,
    save_desktop_settings,
)
from ..security import get_gateway_token_path
from ..services.ledger import get_cost_ledger
from ..services.telemetry import async_get_full_telemetry, get_local_registry

router = APIRouter(tags=["telemetry"])


class DeveloperGatewayToggleRequest(BaseModel):
    """Toggle fixed-port local gateway exposure for external IDEs and MCP clients."""

    enabled: bool


def _token_storage_hint() -> str:
    """Where this computer keeps the token, without printing the account name."""
    path = str(get_gateway_token_path())
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app and path.startswith(local_app):
        return "%LOCALAPPDATA%" + path[len(local_app) :]
    return path.replace(str(pathlib.Path.home()), "~", 1)


@router.get("/api/system/telemetry")
async def system_telemetry() -> JSONResponse:
    """Return cached/parallel hardware and backend telemetry."""
    data = await async_get_full_telemetry()
    return JSONResponse(status_code=200, content=data)


@router.get("/api/system/telemetry/stream")
async def system_telemetry_stream(
    request: Request,
    interval: float = Query(default=3.0, ge=0.5, le=30.0),
) -> StreamingResponse:
    """Stream live system telemetry via Server-Sent Events (SSE)."""

    async def event_generator() -> AsyncIterator[bytes]:
        while True:
            if await request.is_disconnected():
                break
            snapshot = await async_get_full_telemetry()
            yield f"event: telemetry\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n".encode()
            await asyncio.sleep(interval)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "X-Accel-Buffering": "no",
        },
    )


def _gateway_base() -> str:
    port = int(get_active_runtime_info().get("port") or SETTINGS.port)
    return f"http://{SETTINGS.host}:{port}"


async def _describe_hardware() -> dict[str, object]:
    """The user's own profile file if there is one, otherwise what is measured: never the example file."""
    if HARDWARE_PROFILE_FILE.is_file():
        return read_hardware_profile()
    live = await async_get_full_telemetry()
    gpu, ram = live.get("gpu") or {}, live.get("ram") or {}
    return {
        "gpu": {"model": gpu.get("name"), "vramTotalMb": round(float(gpu.get("vramTotalGb") or 0.0) * 1024)},
        "ram": {"totalGb": ram.get("totalGb")},
    }


@router.get("/api/system/config")
async def system_config() -> dict[str, object]:
    """Return data-driven runtime endpoints and hardware capabilities for the UI."""
    gateway_base = _gateway_base()
    return {
        "ok": True,
        "gatewayUrl": gateway_base,
        "unifiedOpenAIUrl": f"{gateway_base}/v1",
        "backends": {
            "ollama": OLLAMA_BASE,
            "heavyMoe": HEAVY_BASE,
            "lmstudio": LMS_BASE,
        },
        "models": {
            "fast": SETTINGS.fast_model,
            "balanced": SETTINGS.balanced_model,
            "heavy": SETTINGS.heavy_model,
            "embedding": SETTINGS.embedding_model,
        },
        "hardware": await _describe_hardware(),
    }


@router.get("/api/registry/local")
async def local_registry() -> dict[str, object]:
    """Return local Ollama, Heavy MoE GGUF, and benchmark inventory."""
    return await asyncio.to_thread(get_local_registry)


@router.get("/api/ledger")
async def cost_token_ledger(
    app_id: str | None = Query(default=None),
    workflow_id: str | None = Query(default=None),
) -> dict[str, object]:
    """Return in-memory Cost/Token Ledger snapshot per `X-App-Id` / `X-Workflow-Id`."""
    return get_cost_ledger().get_snapshot(app_id=app_id, workflow_id=workflow_id)


@router.delete("/api/ledger")
async def reset_cost_token_ledger(
    app_id: str | None = Query(default=None),
    workflow_id: str | None = Query(default=None),
) -> dict[str, object]:
    """Clear the ledger, or only one app and/or workflow, and return what is left."""
    ledger = get_cost_ledger()
    ledger.reset(app_id, workflow_id)
    return ledger.get_snapshot()


@router.get("/api/system/developer-gateway")
async def get_developer_gateway_status() -> dict[str, object]:
    """Return the settings and state of the optional fixed port (:8787)."""
    paths = resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True)
    settings_data = load_desktop_settings(paths.data_dir)
    rt = get_active_runtime_info()
    enabled = bool(settings_data.get("developer_gateway_enabled", False))
    active_port = rt.get("port") or (DEVELOPER_DEFAULT_PORT if enabled else None)
    return {
        "ok": True,
        "enabled": enabled,
        "pinned_port": DEVELOPER_DEFAULT_PORT,
        "fallback_range": f"{DEVELOPER_PORT_RANGE[0]}-{DEVELOPER_PORT_RANGE[1]}",
        "active_port": active_port,
        "ephemeral_default": not enabled,
        "restart_required": bool(rt and bool(rt.get("developer_gateway_pinned")) != enabled),
        "runtime_discovery_file": str(paths.data_dir / "runtime.json"),
    }


@router.post("/api/system/developer-gateway")
async def set_developer_gateway_status(req: DeveloperGatewayToggleRequest) -> dict[str, object]:
    """Save the choice of the fixed port (:8787)."""
    paths = resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True)
    save_desktop_settings(paths.data_dir, {"developer_gateway_enabled": bool(req.enabled)})
    rt = get_active_runtime_info()
    active_port = rt.get("port") or (DEVELOPER_DEFAULT_PORT if req.enabled else None)
    return {
        "ok": True,
        "enabled": bool(req.enabled),
        "pinned_port": DEVELOPER_DEFAULT_PORT,
        "fallback_range": f"{DEVELOPER_PORT_RANGE[0]}-{DEVELOPER_PORT_RANGE[1]}",
        "active_port": active_port,
        "ephemeral_default": not req.enabled,
        "restart_required": bool(rt and bool(rt.get("developer_gateway_pinned")) != bool(req.enabled)),
        "runtime_discovery_file": str(paths.data_dir / "runtime.json"),
    }


@router.get("/api/system/ide-configs")
async def system_ide_configs() -> dict[str, object]:
    """Generate copy-ready local configuration snippets for IDEs and SDKs (token masked)."""
    gateway_base = _gateway_base()
    openai_base = f"{gateway_base}/v1"
    mcp_url = f"{gateway_base}/mcp"
    token_placeholder = "<YOUR_GATEWAY_TOKEN>"

    continue_snippet = "\n".join(
        [
            "name: Kryptos Core",
            "version: 1.0.0",
            "schema: v1",
            "models:",
            "  - name: Kryptos Core",
            "    provider: openai",
            "    model: local-fast",
            f"    apiBase: {openai_base}",
            f"    apiKey: {token_placeholder}",
        ]
    )

    cline_snippet = json.dumps(
        {
            "apiProvider": "openai",
            "openAiBaseUrl": openai_base,
            "openAiApiKey": token_placeholder,
            "openAiModelId": "local-fast",
        },
        indent=2,
    )

    openai_sdk_snippet = "\n".join(
        [
            "from openai import OpenAI",
            "",
            "client = OpenAI(",
            f'    base_url="{openai_base}",',
            f'    api_key="{token_placeholder}",',
            ")",
            "",
            "resp = client.chat.completions.create(",
            '    model="auto",',
            '    messages=[{"role": "user", "content": "Summarize this module."}],',
            ")",
            "print(resp.choices[0].message.content)",
        ]
    )

    mcp_snippet = json.dumps(
        {
            "mcpServers": {
                "kryptos-core": {
                    "type": "http",
                    "url": mcp_url,
                    "headers": {
                        "Authorization": f"Bearer {token_placeholder}",
                    },
                }
            }
        },
        indent=2,
    )

    # Codex reads the key from an environment variable; on Windows `setx` keeps one for the next terminals.
    keep_key = f'setx KRYPTOS_KEY "{token_placeholder}"' if os.name == "nt" else f'export KRYPTOS_KEY="{token_placeholder}"'
    assistants = [
        {
            "id": "claude_code",
            "name": "Claude Code",
            "company": "Anthropic",
            "snippet": (
                f"claude mcp add --transport http --scope user kryptos-core {mcp_url} "
                f'--header "Authorization: Bearer {token_placeholder}"'
            ),
        },
        {
            "id": "codex",
            "name": "Codex (ChatGPT)",
            "company": "OpenAI",
            "snippet": f"{keep_key}\ncodex mcp add kryptos-core --url {mcp_url} --bearer-token-env-var KRYPTOS_KEY",
        },
        {
            "id": "antigravity",
            "name": "Antigravity (Gemini)",
            "company": "Google",
            "snippet": f'agy mcp add --type http -H "Authorization: Bearer {token_placeholder}" kryptos-core {mcp_url}',
        },
    ]

    return {
        "ok": True,
        "gatewayUrl": gateway_base,
        "openaiBaseUrl": openai_base,
        "mcpUrl": mcp_url,
        "tokenPlaceholder": token_placeholder,
        "tokenStorageHint": _token_storage_hint(),
        "createKeyCommand": 'kryptos-core keys create "My editor"',
        "configs": [
            *(
                {**assistant, "subtitle": "Assistant that works online", "filename": "Terminal", "language": "shell"}
                for assistant in assistants
            ),
            {
                "id": "continue",
                "name": "Continue (VS Code / JetBrains)",
                "subtitle": "OpenAI-compatible local gateway models",
                "filename": ".continue/config.yaml",
                "language": "yaml",
                "snippet": continue_snippet,
            },
            {
                "id": "cline",
                "name": "Cline",
                "subtitle": "VS Code autonomous coding extension",
                "filename": "Cline API Settings",
                "language": "json",
                "snippet": cline_snippet,
            },
            {
                "id": "openai_sdk",
                "name": "OpenAI Python SDK",
                "subtitle": "Drop-in local client via /v1/chat/completions",
                "filename": "local_client.py",
                "language": "python",
                "snippet": openai_sdk_snippet,
            },
            {
                "id": "mcp",
                "name": "MCP Client (HTTP JSON-RPC)",
                "subtitle": "Any other program that speaks MCP",
                "filename": "mcp_servers.json",
                "language": "json",
                "snippet": mcp_snippet,
            },
        ],
    }
