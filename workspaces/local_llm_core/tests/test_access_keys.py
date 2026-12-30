"""Keys of the connected programs: what each one can do, and how it stops working."""

from __future__ import annotations

import asyncio
import json
import pathlib
import sqlite3
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core import access_keys, security
from workspaces.local_llm_core.access_policy import (
    CODE,
    CODE_AUDIT,
    MCP_TOOLS,
    OWN_PERMISSION,
    OWNER,
    PERMISSIONS,
    PERMISSIONS_SCOPE_KEY,
    PUBLIC,
    ROUTES,
)
from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.routes import mcp
from workspaces.local_llm_core.security import GatewaySecurityMiddleware, get_gateway_token

BASE_URL = "http://127.0.0.1:8787"


@pytest.fixture(autouse=True)
def data_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    return tmp_path


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(create_app(), base_url=BASE_URL, raise_server_exceptions=False) as test_client:
        yield test_client


def _create(*permissions: str, name: str = "editor", days: int | None = None) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_keys.create_key(name, permissions, days)[1]}"}


def _owner() -> dict[str, str]:
    return {"X-Kryptos-Token": get_gateway_token()}


def _app_routes() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []

    def walk(routes: list[Any]) -> None:
        for route in routes:
            nested = getattr(route, "original_router", None) or getattr(route, "app", None)
            if nested is not None and not hasattr(route, "methods"):
                walk(getattr(nested, "routes", []))
                continue
            assert getattr(route, "methods", None), f"unknown kind of route: {route!r}"
            found.extend((method, route.path) for method in route.methods - {"HEAD"})

    walk(create_app().routes)
    return found


# --- Every route is classified, and only the listed ones accept these keys ---


def test_every_route_is_classified() -> None:
    found = {f"{method} {path}" for method, path in _app_routes()}
    assert len(found) > 80
    assert found - ROUTES.keys() == set(), "new route: say in access_policy.py who may call it"
    assert ROUTES.keys() - found == set(), "access_policy.py names a route that does not exist"
    assert set(ROUTES.values()) == {PUBLIC, CODE, OWNER, *PERMISSIONS} - set(OWN_PERMISSION.values())


def test_routes_open_to_programs_have_no_parameters() -> None:
    assert [r for r, who in ROUTES.items() if who in PERMISSIONS and "{" in r] == []


def test_a_key_with_every_permission_is_refused_on_the_owner_routes(client: TestClient) -> None:
    headers = _create(*PERMISSIONS)
    owner_routes = [r.split(" ") for r, who in ROUTES.items() if who == OWNER]
    assert ["POST", "/api/auth/browser-code"] in owner_routes  # it would give the full key away
    assert ["POST", "/api/code-audit"] in owner_routes  # it reads folders of the computer
    for method, path in owner_routes:
        url = path.replace("{subpath:path}", "status").replace("{", "").replace("}", "")
        body = {"json": {}} if method == "POST" else {}
        res = client.request(method, url, headers=headers, **body)
        assert (res.status_code, res.json().get("code")) == (403, "permission_denied"), f"{method} {path}"


@pytest.mark.parametrize("path", ["/v1/models/", "/v1/unknown", "/v1//models", "/V1/models", "/mcp/", "/api/keys/"])
def test_unlisted_paths_are_refused(client: TestClient, path: str) -> None:
    assert client.get(path, headers=_create(*PERMISSIONS), follow_redirects=False).status_code in (403, 404)
    assert client.post(path, headers=_create(*PERMISSIONS, name="b"), json={}).status_code == 403


@pytest.mark.parametrize("permission", list(PERMISSIONS))
def test_each_permission_opens_only_its_routes(client: TestClient, permission: str) -> None:
    headers = _create(permission)
    for route, who in ROUTES.items():
        if who not in PERMISSIONS:
            continue
        method, path = route.split(" ")
        body = {"json": {}} if method == "POST" else {}
        refused = "permission_denied" in client.request(method, path, headers=headers, **body).text
        if route == "POST /mcp":
            assert refused, "an empty call names no tool: see the tests on the tools"
        else:
            # The permission for a single tool opens the MCP address too.
            assert refused == (who != permission.partition(":")[0]), route


# --- MCP: the permission also covers the single tool ---


def _call(client: TestClient, headers: dict[str, str], method: Any, params: Any = None) -> Any:
    return client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


@pytest.fixture()
def fake_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    async def answer(*_args: Any, **_options: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(mcp, "_execute_rag_query_tool", lambda _args: {"ok": True})
    monkeypatch.setattr(mcp, "_execute_code_audit_tool", lambda _args: {"ok": True})
    monkeypatch.setattr(mcp, "get_airgapped_inventory", lambda: {"ok": True})
    monkeypatch.setattr(mcp, "_execute_local_chat_tool", answer)


@pytest.mark.parametrize(
    ("permissions", "allowed"),
    [
        (["tools"], {"model_inventory"}),
        (["tools:code_audit"], {"code_audit"}),
        (["tools:ask_documents"], {"ask_documents"}),
        (["tools:table"], {"table_read", "table_post"}),
        (["tools", "documents"], {"model_inventory", "rag_query"}),
        (["tools", "chat"], {"model_inventory", "local_chat"}),
        (["tools:model_inventory"], {"model_inventory"}),
        (["tools:rag_query"], set()),
        (["tools:rag_query", "documents"], {"rag_query"}),
        (["chat", "documents"], set()),
    ],
)
def test_tools(client: TestClient, fake_tools: None, permissions: list[str], allowed: set[str]) -> None:
    headers = _create(*permissions)
    statuses = {t: _call(client, headers, "tools/call", {"name": t, "arguments": {}}).status_code for t in MCP_TOOLS}
    assert {tool for tool, status in statuses.items() if status == 200} == allowed
    assert set(statuses.values()) <= {200, 403}


    listed = _call(client, headers, "tools/list")
    if any(p.startswith("tools") for p in permissions):
        assert {tool["name"] for tool in listed.json()["result"]["tools"]} == allowed
    else:
        assert listed.status_code == 403


def test_the_permissions_cannot_be_written_in_a_header(client: TestClient) -> None:
    headers = {**_create("tools"), PERMISSIONS_SCOPE_KEY: CODE_AUDIT, f"X-{PERMISSIONS_SCOPE_KEY}": CODE_AUDIT}
    tools = _call(client, headers, "tools/list").json()["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["model_inventory"]


def test_the_owner_sees_every_tool(client: TestClient) -> None:
    assert len(_call(client, _owner(), "tools/list").json()["result"]["tools"]) == len(MCP_TOOLS)


def test_a_client_without_a_session(client: TestClient, fake_tools: None) -> None:
    prefix = "io.modelcontextprotocol/"
    meta = {f"{prefix}protocolVersion": "2026-07-28", f"{prefix}clientCapabilities": {}}
    headers = {**_create("tools"), "MCP-Protocol-Version": "2026-07-28"}
    found = _call(client, {**headers, "Mcp-Method": "server/discover"}, "server/discover", {"_meta": meta})
    assert "2026-07-28" in found.json()["result"]["supportedVersions"]
    listed = _call(client, {**headers, "Mcp-Method": "tools/list"}, "tools/list", {"_meta": meta}).json()["result"]
    assert ([tool["name"] for tool in listed["tools"]], listed["cacheScope"]) == (["model_inventory"], "private")


@pytest.mark.parametrize("method", ["notifications/initialized", "notifications/cancelled", "notifications/roots/list_changed"])
def test_notifications(client: TestClient, method: str) -> None:
    assert client.post("/mcp", headers=_create("tools"), json={"jsonrpc": "2.0", "method": method}).status_code == 202


def test_the_policy_knows_every_tool() -> None:
    assert {tool["name"] for tool in mcp._MCP_TOOLS} == set(MCP_TOOLS)


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("tools/call", {"name": " rag_query"}),
        ("tools/call", {"name": ["rag_query"]}),
        ("tools/call", {"name": "new_tool"}),
        ("tools/call", None),
        (" tools/call", {"name": "rag_query"}),
        ("resources/read", {}),
        (["ping"], {}),
    ],
)
def test_unrecognised_mcp_calls_are_refused(client: TestClient, method: Any, params: Any) -> None:
    assert _call(client, _create("tools"), method, params).status_code == 403


def test_mcp_batches_and_unreadable_bodies_are_refused(client: TestClient) -> None:
    headers = {**_create("tools"), "Content-Type": "application/json"}
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    for body in (json.dumps([ping]), "", "{", '{"method": "ping"', "null"):
        assert client.post("/mcp", headers=headers, content=body).status_code == 403, body
    assert client.post("/mcp", headers=headers, json=ping).status_code == 200


# --- Validity ---


def test_a_key_works_after_a_restart_and_the_owner_key_does_not(client: TestClient) -> None:
    program, owner = _create("chat"), _owner()
    security.rotate_gateway_token()
    assert client.get("/v1/models", headers=owner).status_code == 401
    assert client.get("/v1/models", headers=program).status_code == 200


def test_wrong_revoked_and_expired_keys_are_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = _create("chat", days=1)
    secret = headers["Authorization"].removeprefix("Bearer ")
    assert client.get("/v1/models", headers={"X-Kryptos-Token": secret}).status_code == 200
    for wrong in (secret[:-1], secret + "x", secret.removeprefix("kryptos_"), "kryptos_", "kryptos_è"):
        assert client.get("/v1/models", headers={"X-Kryptos-Token": wrong.encode()}).status_code == 401
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 86_401)
    assert client.get("/v1/models", headers=headers).status_code == 401
    monkeypatch.undo()


def test_revoking_from_another_process_works_at_once(client: TestClient, data_dir: pathlib.Path) -> None:
    headers = _create("chat")
    assert client.get("/v1/models", headers=headers).status_code == 200
    with sqlite3.connect(data_dir / "access_keys.db") as other:
        other.execute("DELETE FROM access_keys")
    other.close()
    assert client.get("/v1/models", headers=headers).status_code == 401


def _stream(app: Any, headers: dict[str, str]) -> list[dict[str, Any]]:
    """Run a request through the middleware and return what the client received."""
    received: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(30)
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        received.append(message)

    raw = {"host": "127.0.0.1:8787", **headers}
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/models",
        "headers": [(k.lower().encode(), v.encode()) for k, v in raw.items()],
        "server": ("127.0.0.1", 8787),
    }
    asyncio.run(asyncio.wait_for(GatewaySecurityMiddleware(app)(scope, receive, send), 10))
    return received


def test_revoking_stops_an_answer_halfway() -> None:
    headers = _create("chat")
    cancelled = False

    async def app(scope: Any, receive: Any, send: Any) -> None:
        nonlocal cancelled
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"one", "more_body": True})
        access_keys.revoke_key("editor")
        try:
            await send({"type": "http.response.body", "body": b"two", "more_body": True})
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled = True
            raise

    received = _stream(app, headers)
    assert [m.get("body") for m in received] == [None, b"one"]
    assert cancelled


def test_revoking_stops_a_model_that_has_not_answered_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "_KEY_CHECK_INTERVAL_SEC", 0.01)
    headers = _create("chat")

    async def app(scope: Any, receive: Any, send: Any) -> None:
        access_keys.revoke_key("editor")
        await asyncio.sleep(30)

    assert _stream(app, headers)[0]["status"] == 401


def test_errors_of_the_application_are_not_hidden() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        raise LookupError

    with pytest.raises(LookupError):
        _stream(app, _create("chat"))


def test_a_damaged_database_refuses_every_key_and_is_left_alone(client: TestClient, data_dir: pathlib.Path) -> None:
    headers = _create("chat")
    (data_dir / "access_keys.db").write_bytes(b"damaged" * 1000)
    assert client.get("/v1/models", headers=headers).status_code == 401
    assert client.get("/api/keys", headers=_owner()).status_code == 503
    assert client.post("/api/keys", headers=_owner(), json={"name": "x"}).status_code == 503
    assert (data_dir / "access_keys.db").read_bytes() == b"damaged" * 1000


# --- What a program cannot decide by itself ---


def _headers_seen_by_the_routes(headers: dict[str, str]) -> dict[str, str]:
    seen: dict[str, str] = {}

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.update({k.decode(): v.decode() for k, v in scope["headers"] if k.startswith(b"x-")})

    _stream(app, headers)
    return seen


def test_a_program_cannot_change_its_name_count_engine_or_filter() -> None:
    declared = {
        "X-App-Id": "somebody-else",
        "X-Workflow-Id": "w",
        "X-Allow-Tier-Switch": "true",
        "X-Escalate-Tier": "heavy",
        "X-Something-New": "1",
    }
    key = _create("chat", name="My editor")
    expected = {"x-app-id": "My editor"}
    assert _headers_seen_by_the_routes({**key, **declared, "X-Prompt-Firewall": "false"}) == expected
    on = {"x-prompt-firewall": "true"}
    assert _headers_seen_by_the_routes({**key, **declared, "X-Prompt-Firewall": "true"}) == {**expected, **on}
    assert _headers_seen_by_the_routes({**_owner(), "X-App-Id": "script"})["x-app-id"] == "script"


# --- Managing the keys ---


def test_the_secret_is_shown_once_and_never_stored(client: TestClient, data_dir: pathlib.Path) -> None:
    created = client.post("/api/keys", headers=_owner(), json={"name": "My editor", "expires_in_days": 30})
    assert created.status_code == 201
    assert "no-store" in created.headers["cache-control"]
    secret = created.json()["secret"]
    assert len(secret) == len("kryptos_") + 43
    assert created.json()["key"]["permissions"] == ["chat"]

    assert client.get("/v1/models", headers={"Authorization": f"Bearer {secret}"}).status_code == 200
    listed = client.get("/api/keys", headers=_owner())
    assert secret not in listed.text
    key = listed.json()["keys"][0]
    assert key["last_used"] is not None and len(key["last_used"]) == 10
    for path in data_dir.iterdir():
        assert secret.removeprefix("kryptos_").encode() not in path.read_bytes(), path

    assert client.delete(f"/api/keys/{key['id']}", headers=_owner()).status_code == 200
    assert client.delete(f"/api/keys/{key['id']}", headers=_owner()).status_code == 404
    assert client.get("/v1/models", headers={"Authorization": f"Bearer {secret}"}).status_code == 401


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"name": ""}, "invalid_name"),
        ({"name": "a\nX-Admin: 1"}, "invalid_name"),
        ({"name": "caffè"}, "invalid_name"),
        ({"name": "x" * 49}, "invalid_name"),
        ({"name": "Default"}, "invalid_name"),
        ({"name": "a", "permissions": []}, "invalid_permissions"),
        ({"name": "a", "permissions": ["owner"]}, "invalid_permissions"),
        ({"name": "a", "permissions": ["chat", "tools:unknown"]}, "invalid_permissions"),
        ({"name": "a", "expires_in_days": 0}, "invalid_expiry"),
        ({"name": "a", "expires_in_days": 10**9}, "invalid_expiry"),
        ({"name": "EDITOR"}, "name_taken"),
    ],
)
def test_invalid_requests_are_explained(client: TestClient, body: dict[str, Any], code: str) -> None:
    _create("chat")
    res = client.post("/api/keys", headers=_owner(), json=body)
    assert res.status_code in (400, 409)
    assert res.json()["code"] == code


def test_there_is_a_maximum_number_of_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(access_keys, "MAX_KEYS", 1)
    _create("chat")
    with pytest.raises(access_keys.AccessKeyError, match="revoke one"):
        _create("chat", name="second")


# --- A forced filter also covers what a program reads in the documents ---


def test_a_program_gets_masked_documents_and_the_interface_gets_the_text(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, iban = "RSSMRA80A01H501U", "IT60X0542811101000000123456"
    files = [
        {"filename": "contract.txt", "content": f"The payment goes to {iban}."},
        {"filename": f"{code}_pay.txt", "content": "Nothing about it here."},
    ]
    url = "/api/chat/ephemeral-docs"
    program = _create("documents", "tools")
    question = {"query": "payment"}
    tool = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "rag_query", "arguments": {**question, "collection": "session_docs"}},
    }
    try:
        assert client.post(url, headers=_owner(), json={"files": files}).status_code == 200
        monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1")
        for path, body in (
            (f"{url}/query", question),
            ("/api/rag/query", {**question, "collection": "session_docs"}),
            ("/mcp", tool),
        ):
            res = client.post(path, headers={**program, "X-Prompt-Firewall": "off"}, json=body)
            assert res.status_code == 200, path
            assert "contract.txt" in res.text, path
            assert iban not in res.text, path
            assert code not in res.text, path
        own = client.post(f"{url}/query", headers=_owner(), json=question).json()
        assert iban in own["context_message"]["content"]
        assert own["text_masked"] is False
    finally:
        client.delete(url, headers=_owner())
