"""
Who may call each route: one table for the whole gateway.

A key of a connected program works only on the routes listed here with one of its permissions. The comparison
is exact, so a route that is missing, has parameters or ends with an extra slash is refused.
"""

from __future__ import annotations

import json
from collections.abc import Collection

PUBLIC = "public"  # files of the interface
CODE = "code"  # needs a single-use code instead of a key
OWNER = "owner"  # only the full key, which changes at every start
CHAT = "chat"
DOCUMENTS = "documents"
TOOLS = "tools"
# Never included in `tools`: they must be granted by name.
CODE_AUDIT = "tools:code_audit"
ASK_DOCUMENTS = "tools:ask_documents"
TABLE = "tools:table"

PERMISSIONS = {
    CHAT: "Chat, embeddings and list of models",
    DOCUMENTS: "Search in the documents loaded in Kryptos Core",
    TOOLS: "MCP tools, except those that need their own permission",
    CODE_AUDIT: "MCP code audit: it can read any folder that is not a system folder",
    ASK_DOCUMENTS: "MCP questions about the documents: the local model reads them and its answer is returned",
    TABLE: "MCP shared table, where assistants talk to each other",
}

# Each MCP tool, with the permission it needs besides `tools` or `tools:<name>`.
MCP_TOOLS: dict[str, str | None] = {
    "ask_documents": None,
    "code_audit": None,
    "local_chat": CHAT,
    "model_inventory": None,
    "rag_query": DOCUMENTS,
    "table_post": None,
    "table_read": None,
}
# Tools opened by one permission only, which `tools` does not include.
OWN_PERMISSION = {
    "ask_documents": ASK_DOCUMENTS,
    "code_audit": CODE_AUDIT,
    "table_post": TABLE,
    "table_read": TABLE,
}
_MCP_METHODS = frozenset(
    {
        "initialize",
        "notifications/cancelled",
        "notifications/initialized",
        "notifications/roots/list_changed",
        "ping",
        "server/discover",
        "tools/list",
    }
)

# Where the security layer leaves the permissions of a connected program for the routes. A request cannot write
# there: its headers are a separate field of the ASGI scope. Without it, the caller has the full key.
PERMISSIONS_SCOPE_KEY = "kryptos.permissions"

ROUTES: dict[str, str] = {
    "GET /": PUBLIC,
    "GET /assets/{file_path:path}": PUBLIC,
    "GET /favicon.ico": PUBLIC,
    "GET /index.html": PUBLIC,
    "GET /static/{file_path:path}": PUBLIC,
    "POST /api/auth/browser-session": CODE,
    "POST /v1/chat/completions": CHAT,
    "POST /v1/embeddings": CHAT,
    "GET /v1/health": CHAT,
    "GET /v1/models": CHAT,
    "POST /api/chat/ephemeral-docs/query": DOCUMENTS,
    "POST /api/rag/query": DOCUMENTS,
    "POST /mcp": TOOLS,
    "GET /mcp": TOOLS,  # both answer 405: a refusal for lack of permission would look like a failed sign-in
    "DELETE /mcp": TOOLS,
    "POST /api/auth/browser-code": OWNER,
    "GET /api/batch/jobs": OWNER,
    "POST /api/batch/jobs": OWNER,
    "DELETE /api/batch/jobs/{job_id}": OWNER,
    "GET /api/batch/jobs/{job_id}": OWNER,
    "POST /api/batch/jobs/{job_id}/cancel": OWNER,
    "GET /api/batch/jobs/{job_id}/export": OWNER,
    "POST /api/batch/jobs/{job_id}/pause": OWNER,
    "POST /api/batch/jobs/{job_id}/resume": OWNER,
    "GET /api/batch/sizing": OWNER,
    "GET /api/batch/watchdog": OWNER,
    "POST /api/batch/watchdog": OWNER,
    "POST /api/benchmark/compare": OWNER,
    "POST /api/benchmark/compare/cancel": OWNER,
    "GET /api/benchmark/compare/tests": OWNER,
    "POST /api/benchmark/run": OWNER,
    "POST /api/chat": OWNER,
    "DELETE /api/chat/ephemeral-docs": OWNER,
    "GET /api/chat/ephemeral-docs": OWNER,
    "POST /api/chat/ephemeral-docs": OWNER,
    "POST /api/code-audit": OWNER,
    "POST /api/control/engine": OWNER,
    "POST /api/generate": OWNER,
    "POST /api/heavy/chat/completions": OWNER,
    "GET /api/heavy/health": OWNER,
    "GET /api/heavy/models": OWNER,
    "GET /api/keys": OWNER,
    "POST /api/keys": OWNER,
    "DELETE /api/keys/{key_id}": OWNER,
    "DELETE /api/ledger": OWNER,
    "GET /api/ledger": OWNER,
    "GET /api/mcp/audit": OWNER,
    "GET /api/models/catalog": OWNER,
    "GET /api/models/discover-local": OWNER,
    "POST /api/models/download/prepare": OWNER,
    "POST /api/models/download/start": OWNER,
    "GET /api/models/inventory": OWNER,
    "POST /api/models/pin-sha256": OWNER,
    "POST /api/models/verify": OWNER,
    "POST /api/ollama/chat": OWNER,
    "POST /api/ollama/generate": OWNER,
    "GET /api/ollama/ps": OWNER,
    "POST /api/ollama/show": OWNER,
    "GET /api/ollama/tags": OWNER,
    "GET /api/ollama/version": OWNER,
    "POST /api/orchestrator/code-audit": OWNER,
    "GET /api/prompts": OWNER,
    "POST /api/prompts/save": OWNER,
    "DELETE /api/prompts/{prompt_id}": OWNER,
    "GET /api/ps": OWNER,
    "DELETE /api/rag/clear": OWNER,
    "POST /api/rag/clear": OWNER,
    "GET /api/rag/documents/{doc_id}/pages/{page}": OWNER,
    "POST /api/rag/index/stop": OWNER,
    "POST /api/rag/ingest": OWNER,
    "GET /api/rag/status": OWNER,
    "GET /api/registry/local": OWNER,
    "POST /api/show": OWNER,
    "GET /api/system/config": OWNER,
    "GET /api/system/developer-gateway": OWNER,
    "POST /api/system/developer-gateway": OWNER,
    "GET /api/system/hardware-wizard": OWNER,
    "GET /api/system/ide-configs": OWNER,
    "GET /api/system/telemetry": OWNER,
    "GET /api/system/telemetry/stream": OWNER,
    "POST /api/system/tuning-advisor": OWNER,
    "GET /api/system/tuning-bounds": OWNER,
    "DELETE /api/table": OWNER,
    "GET /api/table": OWNER,
    "POST /api/table": OWNER,
    "POST /api/table/control": OWNER,
    "POST /api/table/local-reply": OWNER,
    "POST /api/table/messages": OWNER,
    "POST /api/table/messages/{message_id}/decision": OWNER,
    "GET /api/tags": OWNER,
    "GET /api/version": OWNER,
}


def is_route_allowed(permissions: Collection[str], method: str, path: str) -> bool:
    needed = ROUTES.get(f"{method} {path}")
    if needed == TOOLS:
        return any(p == TOOLS or p.startswith(f"{TOOLS}:") for p in permissions)
    return needed in PERMISSIONS and needed in permissions


def is_mcp_tool_allowed(permissions: Collection[str], tool: str) -> bool:
    if tool in OWN_PERMISSION:
        return OWN_PERMISSION[tool] in permissions
    if TOOLS not in permissions and f"{TOOLS}:{tool}" not in permissions:
        return False
    also_needed = MCP_TOOLS[tool]
    return also_needed is None or also_needed in permissions


def is_mcp_call_allowed(permissions: Collection[str], body: bytes) -> bool:
    """Check the method and the tool named in a request to `/mcp`; anything not recognised is refused."""
    try:
        call = json.loads(body)
        method = call["method"]
        if method != "tools/call":
            return method in _MCP_METHODS
        return is_mcp_tool_allowed(permissions, call["params"]["name"])
    except (ValueError, KeyError, TypeError):
        return False
