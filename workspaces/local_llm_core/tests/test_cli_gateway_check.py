"""The key and the text go only to the gateway started by this user, never to whatever answers on its port."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import subprocess
import sys
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from workspaces.local_llm_core import cli, runtime_state


class Impostor:
    """A program of ours that accepts any request and remembers it."""

    def __init__(self) -> None:
        self.received: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                outer.received.append(f"{self.headers} {body}")
                raw = b'{"code": "c", "choices": [{"message": {"content": "answer"}}]}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture()
def impostor() -> Iterator[Impostor]:
    server = Impostor()
    yield server
    server.server.shutdown()


@pytest.fixture()
def data_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    (tmp_path / "gateway.token").write_text("the-key", encoding="utf-8")
    return tmp_path


def _write_runtime(data_dir: pathlib.Path, *, pid: int, port: int) -> None:
    payload = {"pid": pid, "port": port, "base_url": f"http://127.0.0.1:{port}"}
    (data_dir / "runtime.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize("command", [["chat", "secret text"], ["open", "--print"]])
def test_nothing_is_sent_when_no_gateway_is_running(
    data_dir: pathlib.Path, impostor: Impostor, monkeypatch: pytest.MonkeyPatch, capsys, command: list[str]
) -> None:
    monkeypatch.setattr(runtime_state, "DEVELOPER_DEFAULT_PORT", impostor.port)
    assert cli.main(command) != 0
    assert cli.main([*command, "--base-url", f"http://127.0.0.1:{impostor.port}"]) != 0
    assert impostor.received == []
    assert "kryptos-core serve" in capsys.readouterr().err


@pytest.mark.parametrize("command", [["chat", "secret text"], ["open", "--print"]])
def test_nothing_is_sent_when_another_process_holds_the_port(
    data_dir: pathlib.Path, impostor: Impostor, command: list[str]
) -> None:
    # A live process that is not the one listening: what is left when the gateway stopped badly.
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as other:
        try:
            _write_runtime(data_dir, pid=other.pid, port=impostor.port)
            assert cli.main(command) != 0
        finally:
            other.kill()
    assert impostor.received == []


def test_the_running_gateway_is_recognised(data_dir: pathlib.Path, impostor: Impostor, capsys) -> None:
    _write_runtime(data_dir, pid=os.getpid(), port=impostor.port)
    assert cli.main(["chat", "hello"]) == 0
    assert "the-key" in impostor.received[0]
    # "localhost" may also lead to ::1, so the command always uses the numeric address.
    assert cli.main(["chat", "hello", "--base-url", f"http://localhost:{impostor.port}"]) == 0
    assert "Host: 127.0.0.1:" in impostor.received[1]
    assert runtime_state.read_token_for_url(f"http://localhost:{impostor.port}") is None
    assert runtime_state.read_token_for_url(f"http://[::1]:{impostor.port}") is None


@pytest.mark.parametrize("pid", [None, "x", -1, 2**40])
def test_a_damaged_runtime_file_gives_no_key(
    data_dir: pathlib.Path, impostor: Impostor, monkeypatch: pytest.MonkeyPatch, pid: object
) -> None:
    active = {"pid": pid, "port": impostor.port}
    monkeypatch.setattr(runtime_state, "read_active_runtime", lambda: active)
    assert runtime_state.read_token_for_url(f"http://127.0.0.1:{impostor.port}") is None


def test_the_script_that_starts_the_gateway_records_it_and_cleans_up(
    data_dir: pathlib.Path, monkeypatch: pytest.MonkeyPatch, impostor: Impostor
) -> None:
    """Without the record, `open` and `chat` would not find a gateway started by `start-llm.ps1`."""
    from workspaces.local_llm_core import app, desktop

    links: list[str] = []
    monkeypatch.setattr(
        "uvicorn.run",
        lambda _app, **kwargs: links.append(desktop._attached_window_url(f"http://127.0.0.1:{kwargs['port']}")),
    )
    app.run_server("127.0.0.1", impostor.port)
    assert "#code=" in links[0]
    assert not (data_dir / "runtime.json").exists()
