"""What a new visitor does first: start the gateway, chat from a terminal, run the example, turn the filter on."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from workspaces.local_llm_core.app import create_app
from workspaces.local_llm_core.desktop_shell import EmbeddedServer
from workspaces.local_llm_core.engine.coordinator import get_gateway_coordinator
from workspaces.local_llm_core.prompt_firewall import redact_text
from workspaces.local_llm_core.rag.store import RagStoreManager
from workspaces.local_llm_core.routes import legacy_proxy
from workspaces.local_llm_core.security import get_gateway_token, read_gateway_token
from workspaces.local_llm_core.services import model_manager
from workspaces.local_llm_core.services.batch_runner import _default_llm_chunk_call

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MODEL = "installed-model:latest"
IBAN = "IT60X0542811101000000123456"


class FakeOllama:
    """A local model server with one installed model, which records every request body it receives."""

    def __init__(self) -> None:
        self.bodies: list[str] = []
        self.answer = "LOCAL ANSWER"
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def _reply(self, status: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                self._reply(200, {"version": "0", "models": [{"name": MODEL}], "data": [{"id": MODEL}]})

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if self.path == "/api/show":  # Asked before each request: only the model name may be in it.
                    known = json.loads(body) == {"model": MODEL}
                    self._reply(200 if known else 404, {"details": {}})
                    return
                outer.bodies.append(body)
                if self.path == "/v1/embeddings":
                    self._reply(200, {"data": [{"embedding": [0.1]}]})
                elif json.loads(body).get("model") != MODEL:
                    self._reply(404, {"error": {"message": "model not found"}})
                else:
                    message = {"role": "assistant", "content": outer.answer}
                    if self.path == "/api/chat":
                        self._reply(200, {"message": message, "done": True, "done_reason": "stop"})
                    else:
                        self._reply(200, {"choices": [{"message": message}]})

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> Iterator[FakeOllama]:
    server = FakeOllama()
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    monkeypatch.delenv("KRYPTOS_PROMPT_FIREWALL", raising=False)
    monkeypatch.delenv("LOCAL_LLM_PROMPT_FIREWALL", raising=False)
    monkeypatch.setattr(legacy_proxy, "OLLAMA_BASE", server.url)
    coordinator = get_gateway_coordinator()
    monkeypatch.setattr(coordinator.ollama, "base_url", server.url)

    async def heavy_engine_is_off() -> bool:
        return False

    # Probing a closed port takes about two seconds on Windows.
    monkeypatch.setattr(coordinator.colibri, "health", heavy_engine_is_off)
    yield server
    server.close()


def _post(path: str, body: dict[str, Any], **headers: str) -> httpx.Response:
    with TestClient(create_app(), base_url="http://127.0.0.1:8787") as client:
        return client.post(path, json=body, headers={"X-Kryptos-Token": get_gateway_token(), **headers})


def test_terminal_chat_and_example_reach_a_running_gateway(tmp_path: pathlib.Path) -> None:
    """Separate processes, as in real use: in one process the shared in-memory token would hide a client that cannot read the token file."""
    server = FakeOllama()
    token_file = tmp_path / "gateway.token"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KRYPTOS_", "LOCAL_", "OLLAMA_"))}
    env |= {
        "OLLAMA_HOST": server.url,
        "KRYPTOS_DATA_DIR": str(tmp_path / "data"),
        "KRYPTOS_GATEWAY_TOKEN_FILE": str(token_file),
        "PYTHONUTF8": "1",
    }

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *args], cwd=REPO_ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60, check=False
        )

    cli = ("-m", "workspaces.local_llm_core.cli")
    before_start = run(*cli, "chat", "hello")
    assert before_start.returncode == 1
    assert "kryptos-core serve" in before_start.stderr
    assert not token_file.exists()

    with (tmp_path / "serve.log").open("w") as log:
        gateway = subprocess.Popen([sys.executable, *cli, "serve"], cwd=REPO_ROOT, env=env, stdout=log, stderr=log)
    try:
        runtime_file = tmp_path / "data" / "runtime.json"
        base_url = ""
        for _ in range(150):
            try:
                base_url = json.loads(runtime_file.read_text(encoding="utf-8"))["base_url"]
                httpx.get(base_url, timeout=1)
                break
            except (OSError, ValueError, httpx.HTTPError):
                time.sleep(0.1)
        token = token_file.read_bytes()

        chat = run(*cli, "chat", "--model", MODEL, "hello")
        assert (chat.returncode, chat.stdout.strip()) == (0, "LOCAL ANSWER"), chat.stderr
        script = "examples/financial-due-diligence/run_nda_due_diligence.py"
        example = run(script, "--live-llm", base_url, "--model", MODEL)
        assert example.returncode == 0, example.stderr
        assert "LOCAL ANSWER" in example.stdout

        automatic = run(*cli, "chat", "hello")  # no model chosen: the installed one answers
        assert (automatic.returncode, automatic.stdout.strip()) == (0, "LOCAL ANSWER"), automatic.stderr
        assert token_file.read_bytes() == token, "a client replaced the gateway token"
    finally:
        gateway.terminate()
        gateway.wait(15)
        server.close()


def test_reading_the_token_never_creates_it(tmp_path: pathlib.Path) -> None:
    assert read_gateway_token(tmp_path / "gateway.token") is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("alias", ["auto", "local-fast"])
def test_missing_default_model_explains_what_to_set(
    ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch, alias: str, stream: bool
) -> None:
    monkeypatch.setenv("LOCAL_FAST_MODEL", "not-installed:latest")
    messages = [{"role": "user", "content": "hello"}]
    text = _post("/v1/chat/completions", {"model": alias, "messages": messages, "stream": stream}).text
    assert "LOCAL_FAST_MODEL" in text
    assert "not-installed:latest" in text


FILTERED_ROUTES = [
    ("/v1/chat/completions", {"messages": [{"role": "user", "content": f"pay {IBAN}"}]}),
    ("/v1/embeddings", {"input": [f"pay {IBAN}"]}),
    ("/api/chat", {"messages": [{"role": "user", "content": f"pay {IBAN}"}]}),
    ("/api/ollama/chat", {"messages": [{"role": "user", "content": f"pay {IBAN}"}]}),
    ("/api/generate", {"prompt": f"pay {IBAN}"}),
]


@pytest.mark.parametrize(("path", "body"), FILTERED_ROUTES)
@pytest.mark.parametrize("switch", ["header", "environment", "off"])
def test_filter_covers_every_route_that_reaches_the_model(
    ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, Any], switch: str
) -> None:
    if switch == "environment":
        monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1")
    headers = {"X-Prompt-Firewall": "true"} if switch == "header" else {}
    resp = _post(path, {"model": MODEL, **body}, **headers)
    assert resp.status_code == 200
    assert len(ollama.bodies) == 1
    assert (IBAN in ollama.bodies[0]) is (switch == "off")
    assert resp.headers.get("X-Prompt-Firewall-Redactions") == (None if switch == "off" else "1")


def test_filter_never_forwards_a_body_it_cannot_read(ollama: FakeOllama) -> None:
    with TestClient(create_app(), base_url="http://127.0.0.1:8787") as client:
        headers = {
            "X-Kryptos-Token": get_gateway_token(),
            "X-Prompt-Firewall": "true",
            "Content-Type": "application/json",
        }
        assert client.post("/api/generate", content=f"{{{IBAN}", headers=headers).status_code == 400
    assert ollama.bodies == []


@pytest.mark.anyio
async def test_batch_call_reaches_the_model_and_follows_the_filter(
    ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KRYPTOS_PROMPT_FIREWALL", "1")
    answer = await _default_llm_chunk_call(MODEL, [{"role": "user", "content": f"pay {IBAN}"}], 2048)
    assert answer == "LOCAL ANSWER"
    assert IBAN not in ollama.bodies[0]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_mcp_local_chat_returns_the_answer(ollama: FakeOllama) -> None:
    ollama.answer = "<think>hmm</think>LOCAL ANSWER"
    params = {"name": "local_chat", "arguments": {"prompt": "hello", "model": MODEL}}
    resp = _post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
    assert resp.status_code == 200
    assert "LOCAL ANSWER" in resp.text
    assert "hmm" not in resp.text


def test_mcp_local_chat_follows_the_filter(ollama: FakeOllama) -> None:
    params = {"name": "local_chat", "arguments": {"prompt": f"pay {IBAN}", "model": MODEL}}
    resp = _post(
        "/mcp",
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
        **{"X-Prompt-Firewall": "true"},
    )
    assert resp.status_code == 200
    assert len(ollama.bodies) == 1
    assert IBAN not in ollama.bodies[0]
    assert "[IBAN_1]" in ollama.bodies[0]


@pytest.mark.parametrize(
    "written",
    [
        IBAN,
        IBAN.lower(),
        "IT60 X054 2811 1010 0000 0123 456",
        "it60-x054-2811-1010-0000-0123-456",
        "IT60\u00a0X054\u00a02811\u00a01010\u00a00000\u00a00123\u00a0456",
        "gb29 nwbk 6016 1331 9268 19",
        "de89370400440532013000",
    ],
)
def test_iban_is_masked_however_it_is_written(written: str) -> None:
    masked, counts = redact_text(f"please pay {written} by friday")
    assert masked == "please pay [REDACTED:IBAN] by friday"
    assert counts["iban"] == 1


@pytest.mark.parametrize(
    "text",
    [
        "FY2025 Consolidated Revenue and Adjusted EBITDA Margin",
        "fy2025 consolidated revenue and adjusted margin",
        "it60x0542811101000000123457",  # wrong check digits
        "commit de89aa37040044053201300011223344",
    ],
)
def test_ordinary_text_is_not_mistaken_for_an_iban(text: str) -> None:
    assert redact_text(text)[0] == text


@pytest.mark.parametrize("name", ["deck.pptx", "scan.pdf"])
def test_unreadable_documents_are_refused_with_a_reason(tmp_path: pathlib.Path, name: str) -> None:
    content = b"PK\x03\x04"
    if name.endswith(".pdf"):
        pymupdf = pytest.importorskip("pymupdf")
        doc = pymupdf.open()
        doc.new_page()
        content = doc.tobytes()
    with pytest.raises(ValueError, match="not supported|No selectable text"):
        RagStoreManager(vault_root=tmp_path).ingest(content, name, mode="ghost")


@pytest.mark.anyio
async def test_download_without_a_published_digest_is_not_called_verified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setenv("KRYPTOS_MODELS_DIR", str(tmp_path))
    body = b"GGUF" + b"0" * 64

    def handler(request: httpx.Request) -> httpx.Response:
        content = b"" if request.method == "HEAD" else body
        return httpx.Response(200, headers={"Content-Length": str(len(body))}, content=content)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        prepared = await model_manager.prepare_model_download(
            custom_url="https://huggingface.co/example/repo/resolve/main/no-digest.gguf", head_client=client
        )
        raw = [
            event
            async for event in model_manager.stream_resumable_model_download(
                prepared["download_token"], confirm_authorize=True, http_client=client
            )
        ]
    last = json.loads(raw[-1].decode().removeprefix("data: "))
    assert (tmp_path / "no-digest.gguf").read_bytes() == body
    assert last["stage"] == "completed"
    assert last["verified"] is False
    assert last["status"] == "UNVERIFIED_NO_MANIFEST"


def test_powershell_scripts_can_be_read_by_windows_powershell() -> None:
    # Without a BOM, the PowerShell included in Windows misreads UTF-8: a dash inside a string ends it and the
    # launcher stops before starting.
    scripts = [p for folder in ("launcher", "scripts", "workspaces") for p in (REPO_ROOT / folder).rglob("*.ps1")]
    assert scripts
    unreadable = [
        p.name for p in scripts if not p.read_bytes().isascii() and not p.read_bytes().startswith(b"\xef\xbb\xbf")
    ]
    assert unreadable == []


def test_embedded_server_starts_without_a_console(monkeypatch: pytest.MonkeyPatch) -> None:
    # The Windows launcher uses pythonw, where stdout and stderr are None.
    server = EmbeddedServer(create_app(), port=0)
    with monkeypatch.context() as no_console:
        no_console.setattr(sys, "stdout", None)
        no_console.setattr(sys, "stderr", None)
        base_url = server.start(timeout=20)
        try:
            assert httpx.get(f"{base_url}/").status_code == 200
        finally:
            server.stop()


def test_launcher_does_not_hide_the_app_window() -> None:
    launcher = (REPO_ROOT / "launcher" / "launch-app.ps1").read_text(encoding="utf-8-sig")
    start = re.search(r"Start-Process -FilePath \$pyExe.*", launcher)
    assert start is not None
    assert "Hidden" not in start.group(0)


def test_window_and_tray_use_different_locks() -> None:
    """A shared lock name would let the tray icon keep the desktop window from opening."""
    tray = (REPO_ROOT / "launcher" / "tray-app.ps1").read_text(encoding="utf-8")
    names = re.findall(r'"Local\\(\w+)"', tray)
    assert names == ["KryptosCore_Tray_v1"]
    assert "LocalLLM\\gateway.token" in tray  # still read for older installs, after the current path
    assert tray.index("KryptosCore\\gateway.token") < tray.index("LocalLLM\\gateway.token")
