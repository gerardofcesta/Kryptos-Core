"""`/mcp` for clients of every declared protocol version: with `initialize`, and without a session (2026-07-28)."""

from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.routes.mcp import get_mcp_audit_logger
from workspaces.local_llm_core.tests.fakes import FakeEngine

LEGACY = ["2025-11-25", "2025-06-18", "2025-03-26"]
MODERN = "2026-07-28"
ALL = [MODERN, *LEGACY]
TOOLS = ("rag_query", "code_audit", "local_chat", "ask_documents", "table_read", "table_post", "model_inventory")
META = "io.modelcontextprotocol/"


def _message(method: str, params: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params is not None else {}), **extra}


def _meta(version: Any = MODERN, capabilities: Any = None) -> dict[str, Any]:
    return {f"{META}protocolVersion": version, f"{META}clientCapabilities": capabilities or {}}


def _modern(
    client: TestClient, method: str, params: dict[str, Any] | None = None, headers: dict[str, str | None] | None = None
) -> httpx.Response:
    params = {"_meta": _meta(), **(params or {})}
    sent: dict[str, str | None] = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if method == "tools/call":
        sent["Mcp-Name"] = params["name"]
    sent |= headers or {}
    return client.post("/mcp", json=_message(method, params), headers={k: v for k, v in sent.items() if v is not None})


def _call(client: TestClient, version: str, name: str, arguments: Any) -> httpx.Response:
    params = {"name": name, "arguments": arguments}
    if version == MODERN:
        return _modern(client, "tools/call", params)
    return client.post("/mcp", json=_message("tools/call", params), headers={"MCP-Protocol-Version": version})


# --- Clients that open with `initialize` ---


@pytest.mark.parametrize("version", LEGACY)
def test_initialize_session(client: TestClient, version: str) -> None:
    params = {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "ide", "version": "1"}}
    hello = client.post("/mcp", json=_message("initialize", params))
    assert hello.status_code == 200
    assert hello.json()["result"]["protocolVersion"] == version
    assert hello.json()["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert "Mcp-Session-Id" not in hello.headers

    headers = {"MCP-Protocol-Version": version}
    ready = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers)
    assert (ready.status_code, ready.content) == (202, b"")
    assert client.post("/mcp", json=_message("ping"), headers=headers).json()["result"] == {}
    tools = client.post("/mcp", json=_message("tools/list"), headers=headers).json()["result"]["tools"]
    assert [tool["name"] for tool in tools] == list(TOOLS)


@pytest.mark.parametrize("asked", ["2024-11-05", MODERN, "2099-01-01", None])
def test_initialize_answers_with_the_latest_version_it_can_use(client: TestClient, asked: str | None) -> None:
    res = client.post("/mcp", json=_message("initialize", {"protocolVersion": asked} if asked else {}))
    assert res.json()["result"]["protocolVersion"] == "2025-11-25"


def test_unknown_version_header_is_refused(client: TestClient) -> None:
    res = client.post("/mcp", json=_message("tools/list"), headers={"MCP-Protocol-Version": "2099-01-01"})
    assert res.status_code == 400


def test_client_that_sends_no_version_header(client: TestClient) -> None:
    assert client.post("/mcp", json=_message("tools/list")).status_code == 200


def test_batch_only_for_the_version_that_has_it(client: TestClient) -> None:
    batch = [_message("ping"), {"jsonrpc": "2.0", "method": "notifications/initialized"}, _message("nope", id="b"), 5]
    replies = client.post("/mcp", json=batch).json()
    assert [(reply["id"], reply.get("error", {}).get("code")) for reply in replies] == [(1, None), ("b", -32601), (None, -32600)]
    assert client.post("/mcp", json=batch[1:2]).status_code == 202
    assert client.post("/mcp", json=[]).json()["error"]["code"] == -32600
    refused = client.post("/mcp", json=batch, headers={"MCP-Protocol-Version": "2025-06-18"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (400, -32600)


def test_unknown_method_with_initialize(client: TestClient) -> None:
    res = client.post("/mcp", json=_message("resources/list"))
    assert (res.status_code, res.json()["error"]["code"]) == (200, -32601)


# --- Clients of 2026-07-28 ---


def test_discover(client: TestClient) -> None:
    res = _modern(client, "server/discover")
    result = res.json()["result"]
    assert res.status_code == 200
    assert result["supportedVersions"] == ALL
    assert result["capabilities"] == {"tools": {}}
    assert result["resultType"] == "complete"
    assert result["ttlMs"] >= 0
    assert result["cacheScope"] in ("public", "private")
    assert result["_meta"][f"{META}serverInfo"]["name"] == "kryptos-core-mcp-gateway"


def test_modern_list_without_any_handshake(client: TestClient) -> None:
    result = _modern(client, "tools/list").json()["result"]
    assert len(result["tools"]) == len(TOOLS)
    assert result["resultType"] == "complete"
    assert result["ttlMs"] >= 0
    assert result["cacheScope"] in ("public", "private")


@pytest.mark.parametrize("missing", ["protocolVersion", "clientCapabilities"])
def test_modern_request_without_its_fields(client: TestClient, missing: str) -> None:
    meta = _meta()
    del meta[META + missing]
    res = _modern(client, "tools/list", {"_meta": meta})
    assert (res.status_code, res.json()["error"]["code"]) == (400, -32602)


@pytest.mark.parametrize(
    "headers",
    [
        {"MCP-Protocol-Version": None},
        {"MCP-Protocol-Version": "2025-11-25"},
        {"Mcp-Method": None},
        {"Mcp-Method": "tools/list"},
        {"Mcp-Name": None},
        {"Mcp-Name": "code_audit"},
        {"Mcp-Name": "=?base64?!!?="},
    ],
)
def test_headers_must_match_the_body(client: TestClient, headers: dict[str, str | None]) -> None:
    res = _modern(client, "tools/call", {"name": "model_inventory", "arguments": {}}, headers)
    assert (res.status_code, res.json()["error"]["code"]) == (400, -32020)


def test_encoded_name_header(client: TestClient) -> None:
    encoded = f"=?base64?{base64.b64encode(b'model_inventory').decode()}?="
    res = _modern(client, "tools/call", {"name": "model_inventory", "arguments": {}}, {"Mcp-Name": encoded})
    assert res.json()["result"]["isError"] is False


def test_version_from_the_future(client: TestClient) -> None:
    res = _modern(client, "tools/list", {"_meta": _meta("2099-01-01")}, {"MCP-Protocol-Version": "2099-01-01"})
    assert res.status_code == 400
    assert res.json()["error"]["code"] == -32022
    assert res.json()["error"]["data"] == {"supported": ALL, "requested": "2099-01-01"}


@pytest.mark.parametrize("method", ["initialize", "ping", "subscriptions/listen", "resources/list"])
def test_methods_that_are_not_there(client: TestClient, method: str) -> None:
    res = _modern(client, method)
    assert (res.status_code, res.json()["error"]["code"]) == (404, -32601)


def test_both_kinds_of_clients_at_the_same_time(client: TestClient) -> None:
    assert _modern(client, "tools/list").status_code == 200
    assert client.post("/mcp", json=_message("initialize", {"protocolVersion": "2025-06-18"})).status_code == 200
    assert _modern(client, "tools/list").status_code == 200


# --- Messages ---


@pytest.mark.parametrize("method", ["get", "delete"])
def test_no_stream_and_no_session_to_close(client: TestClient, method: str) -> None:
    assert getattr(client, method)("/mcp").status_code == 405


@pytest.mark.parametrize("body", [b"{", b"\xff"])
def test_unreadable_body(client: TestClient, body: bytes) -> None:
    res = client.post("/mcp", content=body, headers={"Content-Type": "application/json"})
    assert (res.status_code, res.json()["error"]["code"]) == (400, -32700)


@pytest.mark.parametrize("body", [5, {}, {"jsonrpc": "1.0", "id": 1, "method": "ping"}, _message("ping", id=None), _message("ping", id=[1])])
def test_malformed_message(client: TestClient, body: Any) -> None:
    res = client.post("/mcp", json=body)
    assert (res.status_code, res.json()["error"]["code"]) == (400, -32600)


def test_a_notification_never_runs_a_tool(client: TestClient, engine: FakeEngine) -> None:
    message = _message("tools/call", {"name": "local_chat", "arguments": {"prompt": "hi", "model": "m"}})
    del message["id"]
    assert client.post("/mcp", json=message).status_code == 202
    assert engine.sent == []


# --- Tools ---


@pytest.mark.parametrize("version", ALL)
@pytest.mark.parametrize(
    "prompt",
    [
        "Summarize https://example.com/page and compare it with http://10.0.0.5:8080",
        "Is 169.254.169.254 the metadata address?",
        "Explain why .env and id_rsa must not be in git, and what ../ means",
        "file:///etc/passwd",
        "\\\\server\\share",
        "a\x00b",
    ],
)
def test_chat_accepts_any_text(client: TestClient, engine: FakeEngine, version: str, prompt: str) -> None:
    res = _call(client, version, "local_chat", {"prompt": prompt, "model": "m"})
    assert res.json()["result"]["isError"] is False
    assert engine.sent[0]["messages"][-1]["content"] == prompt


@pytest.mark.parametrize("version", ALL)
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("local_chat", {}),
        ("local_chat", {"prompt": 5}),
        ("local_chat", {"prompt": "hi", "url": "https://example.com"}),
        ("rag_query", {"query": "x", "mode": "other"}),
        ("rag_query", {"query": "x", "top_k": "many"}),
        ("rag_query", {"query": "x", "top_k": 500}),
        ("code_audit", {"target_path": ""}),
    ],
)
def test_wrong_arguments_are_explained_to_the_model(client: TestClient, version: str, name: str, arguments: Any) -> None:
    res = _call(client, version, name, arguments)
    assert res.status_code == 200
    assert res.json()["result"]["isError"] is True
    assert res.json()["result"]["content"][0]["text"].startswith("Invalid arguments: ")


@pytest.mark.parametrize("version", ALL)
def test_unknown_tool(client: TestClient, version: str) -> None:
    res = _call(client, version, "nope", {})
    assert res.status_code == 200
    assert res.json()["error"] == {"code": -32602, "message": "Unknown tool: nope"}


@pytest.mark.parametrize("params", [{}, {"name": 5}, {"name": "local_chat", "arguments": []}])
def test_malformed_call(client: TestClient, params: dict[str, Any]) -> None:
    assert client.post("/mcp", json=_message("tools/call", params)).json()["error"]["code"] == -32602


def test_engine_failure_is_a_result(client: TestClient, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    engine.status, engine.reply = 500, {"error": {"message": "out of memory"}}
    result = _call(client, MODERN, "local_chat", {"prompt": "hi", "model": "m"}).json()["result"]
    assert (result["isError"], result["content"][0]["text"]) == (True, "out of memory")

    async def crash(*_: Any, **__: Any) -> Any:
        raise httpx.ReadError("cut")

    monkeypatch.setattr(get_gateway_coordinator().ollama, "chat_completions", crash)
    assert _call(client, MODERN, "local_chat", {"prompt": "hi", "model": "m"}).json()["result"]["isError"] is True


@pytest.mark.parametrize("path", ["../secret", "C:/x/.env", "//server/share", "%252e%252e%252fx", "a\x00b"])
def test_paths_are_still_checked_where_files_are_read(client: TestClient, path: str) -> None:
    get_mcp_audit_logger().clear()
    result = _call(client, MODERN, "code_audit", {"target_path": path}).json()["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"].startswith("Access denied")
    assert get_mcp_audit_logger().list_entries()[-1]["decision"] == "deny"


@pytest.mark.parametrize("mode", ["ghost", "vault"])
@pytest.mark.parametrize("collection", ["../secret", "..", "a/b", "C:\\x"])
@pytest.mark.parametrize(("tool", "text"), [("rag_query", "query"), ("ask_documents", "question")])
def test_a_collection_cannot_name_another_folder(
    client: TestClient, mode: str, collection: str, tool: str, text: str
) -> None:
    result = _call(client, MODERN, tool, {text: "x", "mode": mode, "collection": collection}).json()["result"]
    assert (result["isError"], result["content"][0]["text"].startswith("Invalid collection name")) == (True, True)


def test_audit_log_has_no_text_of_the_request(client: TestClient, engine: FakeEngine) -> None:
    get_mcp_audit_logger().clear()
    _call(client, MODERN, "local_chat", {"prompt": "my-secret-text", "model": "m"})
    _call(client, MODERN, "rag_query", {"query": "x", "mode": "my-secret-text"})
    assert [entry["decision"] for entry in get_mcp_audit_logger().list_entries()] == ["allow", "deny"]
    assert "my-secret-text" not in get_mcp_audit_logger().get_jsonl()
