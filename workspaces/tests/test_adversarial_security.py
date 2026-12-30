"""Attacks against the gateway, tried as an outside program or page would."""

from __future__ import annotations

import asyncio
import pathlib
import sys
from unittest import mock

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.prompt_firewall import redact_messages, redact_text
from workspaces.local_llm_core.rag.store import RagSearch
from workspaces.local_llm_core.security import get_gateway_token
from workspaces.local_llm_core.services.model_manager import (
    _validate_allowlisted_download_url,
    prepare_model_download,
)


def _auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs = {
        "Host": "127.0.0.1:8787",
        "X-Local-LLM-Token": get_gateway_token(),
        "Content-Type": "application/json",
    }
    if extra:
        hdrs.update(extra)
    return hdrs


def _synthetic_secrets() -> dict[str, str]:
    # Constructed via concatenation so static regex secret scanners ignore test fixtures.
    return {
        "pem": "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END " + "RSA PRIVATE KEY-----",
        "openai": "sk-" + "test_" + "A1b2C3d4E5f6G7h8I9j0K1l2",
        "github": "ghp_" + "9Z8Y7X6W5V4U3T2S1R0Q9P8O7N6M5L4K3J2I",
        "aws": "AKIA" + "IOSFODNN7EXAMPLE",
        "iban": "IT60X0542811101000000123456",
        "cf": "RSSMRA85M01H501Z",
        "email": "security-test@example.invalid",
    }


def test_ssrf_allowlist_and_redirect_traps_blocked(tmp_path: pathlib.Path) -> None:
    evil_urls = [
        "http://169.254.169.254/latest/meta-data/",
        "https://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:22/",
        "https://[::1]/model.gguf",
        "http://[::ffff:127.0.0.1]/model.gguf",
        "https://[::ffff:127.0.0.1]/model.gguf",
        "https://2130706433/model.gguf",
        "https://2852039166/latest/meta-data/",
        "https://0177.0.0.1/model.gguf",
        "https://0x7f000001/model.gguf",
        "https://huggingface.co@127.0.0.1/model.gguf",
        "https://huggingface.co:8443/org/repo/resolve/main/m.gguf",
        "file:///etc/passwd",
    ]
    for url in evil_urls:
        with pytest.raises(PermissionError):
            _validate_allowlisted_download_url(url)

    # Mock 302 redirect from valid allowlisted host -> cloud metadata internal IP
    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "huggingface.co":
            return httpx.Response(
                302,
                headers={"Location": "http://169.254.169.254/latest/meta-data/"},
            )
        return httpx.Response(200, content=b"should-never-reach")

    async def _exercise_prepare() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_redirect_handler),
            follow_redirects=False,
        ) as client:
            with pytest.raises(PermissionError):
                await prepare_model_download(
                    custom_url="https://huggingface.co/org/repo/resolve/main/model.gguf",
                    models_dir=tmp_path,
                    head_client=client,
                )

    asyncio.run(_exercise_prepare())


def test_mcp_never_opens_addresses_and_blocks_encoded_traversal() -> None:
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        # A search text is data: an address in it is looked up in the documents and never opened.
        addresses = ["http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:22", "http://[::1]:8080/", "file:///etc/passwd"]
        with mock.patch("socket.socket.connect", side_effect=AssertionError("network used")):
            for address in addresses:
                resp = client.post(
                    "/mcp",
                    headers=_auth_headers(),
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "rag_query", "arguments": {"query": address}},
                    },
                )
                assert resp.json()["result"]["structuredContent"]["count"] == 0

        path_vectors = [
            "%252e%252e%252f%252e%252e%252fetc%252fshadow",
            "safe/../../.env",
            "ok.txt\x00.md",
            "\\\\server\\share\\secret",
        ]
        for bad_path in path_vectors:
            resp = client.post(
                "/mcp",
                headers=_auth_headers(),
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "code_audit", "arguments": {"target_path": bad_path}},
                },
            )
            assert resp.json()["result"]["isError"] is True, f"Path vector not blocked: {bad_path}"
            assert "Access denied" in resp.text


def test_gateway_dns_rebinding_origin_csrf_and_auth_enforcement() -> None:
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        # Host header DNS rebinding
        r_host = client.get("/api/telemetry", headers={"Host": "evil.com"})
        assert r_host.status_code == 403

        # Malicious / null Origin & cross-site Sec-Fetch-Site
        for bad_hdrs in (
            {"Origin": "https://attacker.example", "X-Local-LLM-Token": get_gateway_token()},
            {"Origin": "null", "X-Local-LLM-Token": get_gateway_token()},
            {"Sec-Fetch-Site": "cross-site", "X-Local-LLM-Token": get_gateway_token()},
        ):
            r_csrf = client.post(
                "/api/prompts/save",
                headers={"Host": "127.0.0.1:8787", "Content-Type": "application/json", **bad_hdrs},
                json={"id": "x", "content": "hi"},
            )
            assert r_csrf.status_code == 403
            assert "Sec-Fetch-Site" in r_csrf.json()["error"]  # refused for its origin, not for its content

        # Missing / invalid auth token -> 401
        r_noauth = client.post(
            "/api/prompts/save",
            headers={"Host": "127.0.0.1:8787", "Content-Type": "application/json"},
            json={"id": "x", "content": "hi"},
        )
        assert r_noauth.status_code == 401

        # Wrong Content-Type -> 415
        r_ctype = client.post(
            "/api/prompts/save",
            headers={
                "Host": "127.0.0.1:8787",
                "X-Local-LLM-Token": get_gateway_token(),
                "Content-Type": "text/plain",
            },
            content="id=x",
        )
        assert r_ctype.status_code == 415


def test_prompt_firewall_unit_and_endpoints() -> None:
    s = _synthetic_secrets()
    sample = (
        f"Key:\n{s['pem']}\n"
        f"OpenAI={s['openai']} GH={s['github']} AWS={s['aws']}\n"
        f"IBAN={s['iban']} CF={s['cf']} Mail={s['email']}"
    )
    redacted, counts = redact_text(sample)
    assert counts["private_key"] == 1
    assert counts["api_token"] == 3
    assert counts["iban"] == 1
    assert counts["codice_fiscale"] == 1
    assert counts["email"] == 1
    for secret_val in s.values():
        assert secret_val not in redacted
    assert "[REDACTED:PRIVATE_KEY]" in redacted
    assert "[REDACTED:API_TOKEN]" in redacted
    assert "[REDACTED:IBAN]" in redacted
    assert "[REDACTED:CODICE_FISCALE]" in redacted
    assert "[REDACTED:EMAIL]" in redacted

    msgs, msg_counts = redact_messages([{"role": "user", "content": sample}])
    assert sum(msg_counts.values()) == 7
    assert s["openai"] not in msgs[0]["content"]

    app = create_app()
    captured_payloads: list[dict[str, object]] = []

    class _FakeCoord:
        def resolve_model(self, model: str) -> object:
            return mock.MagicMock(
                alias="local-fast",
                tier="fast",
                backend_name="ollama",
                concrete_model="qwen2.5:7b-instruct",
            )

        async def ensure_tier(self, tier: str, allow_tier_switch: bool = False) -> bool:
            return False

        async def locate_model(self, spec: object) -> object:
            return spec

        def get_fast_num_ctx(self) -> int:
            return 8192

        def get_backend(self, name: str) -> object:
            backend = mock.MagicMock()

            async def _chat(payload: dict[str, object]) -> tuple[int, dict[str, object]]:
                captured_payloads.append(payload)
                return 200, {
                    "id": "chatcmpl-fw",
                    "object": "chat.completion",
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "sanitized ok"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3},
                }

            backend.chat_completions = _chat
            return backend

    with mock.patch(
        "workspaces.local_llm_core.routes.openai_v1.get_gateway_coordinator",
        return_value=_FakeCoord(),
    ):
        with TestClient(app, base_url="http://127.0.0.1:8787") as client:
            r_v1 = client.post(
                "/v1/chat/completions",
                headers=_auth_headers({"X-Prompt-Firewall": "true"}),
                json={
                    "model": "local-fast",
                    "messages": [{"role": "user", "content": f"Token {s['openai']} Email {s['email']}"}],
                },
            )
            assert r_v1.status_code == 200
            assert r_v1.headers.get("X-Prompt-Firewall") == "active"
            assert int(r_v1.headers.get("X-Prompt-Firewall-Redactions") or "0") >= 2
            forwarded_msg = captured_payloads[0]["messages"][0]["content"]  # type: ignore[index]
            assert s["openai"] not in forwarded_msg
            assert s["email"] not in forwarded_msg

            # /mcp with X-Prompt-Firewall: true redacts PII before calling rag_query
            captured_queries: list[str] = []

            class _FakeRag:
                async def find(self, query: str, **kwargs: object) -> RagSearch:
                    captured_queries.append(query)
                    return RagSearch([], "no_documents", [], 0, [])

            with mock.patch(
                "workspaces.local_llm_core.routes.mcp.get_rag_manager",
                return_value=_FakeRag(),
            ):
                r_mcp = client.post(
                    "/mcp",
                    headers=_auth_headers({"X-Prompt-Firewall": "true"}),
                    json={
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {
                            "name": "rag_query",
                            "arguments": {"query": f"Find CF {s['cf']} for {s['email']}"},
                        },
                    },
                )
                assert r_mcp.status_code == 200
                assert s["cf"] not in captured_queries[0]
                assert "[REDACTED:CODICE_FISCALE]" in captured_queries[0]
