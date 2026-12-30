"""A second `serve` must leave the running gateway alone: same key, same runtime.json."""

from __future__ import annotations

import json
import pathlib
import socket
from collections.abc import Iterator

import pytest
import uvicorn

from workspaces.local_llm_core import cli, runtime_state


@pytest.fixture()
def data_dir(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("KRYPTOS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KRYPTOS_GATEWAY_TOKEN_FILE", str(tmp_path / "gateway.token"))
    (tmp_path / "gateway.token").write_text("first-key", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def listening_port() -> Iterator[int]:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        yield busy.getsockname()[1]


@pytest.fixture()
def started(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replace the server loop: record the port it would serve."""
    ports: list[int] = []

    def run(self: uvicorn.Server, sockets: list[socket.socket] | None = None) -> None:
        ports.extend(sock.getsockname()[1] for sock in sockets or [])
        self.started = True

    monkeypatch.setattr(uvicorn.Server, "run", run)
    return ports


@pytest.mark.parametrize("port", ["0", "same"])
def test_second_serve_stops_before_touching_anything(
    port: str, data_dir: pathlib.Path, listening_port: int, started: list[int], capsys: pytest.CaptureFixture[str]
) -> None:
    runtime = runtime_state.write_runtime_file(data_dir, host="127.0.0.1", port=listening_port, developer_gateway_pinned=False)
    before = runtime.read_text(encoding="utf-8")
    assert cli.main(["serve", "--port", str(listening_port) if port == "same" else port]) == 1
    assert started == []
    assert (data_dir / "gateway.token").read_text(encoding="utf-8") == "first-key"
    assert runtime.read_text(encoding="utf-8") == before
    assert "kryptos-core open" in capsys.readouterr().err


@pytest.mark.parametrize("port", ["busy", "99999"])
def test_unusable_port_is_reported_and_writes_nothing(
    port: str, data_dir: pathlib.Path, listening_port: int, started: list[int], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["serve", "--port", str(listening_port) if port == "busy" else port]) == 1
    assert started == []
    assert not (data_dir / "runtime.json").exists()
    assert "port" in capsys.readouterr().err


def test_leftover_runtime_file_does_not_block_a_new_start(data_dir: pathlib.Path, started: list[int]) -> None:
    # The recorded process exists, but nothing listens on its port: the PID was reused after a crash.
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        runtime_state.write_runtime_file(
            data_dir, host="127.0.0.1", port=free.getsockname()[1], developer_gateway_pinned=False
        )
    assert cli.main(["serve"]) == 0
    assert len(started) == 1


def test_only_the_writer_removes_the_runtime_file(data_dir: pathlib.Path) -> None:
    runtime = runtime_state.write_runtime_file(data_dir, host="127.0.0.1", port=1, developer_gateway_pinned=False)
    data = json.loads(runtime.read_text(encoding="utf-8"))
    runtime.write_text(json.dumps({**data, "pid": data["pid"] + 1}), encoding="utf-8")
    runtime_state.remove_runtime_file(runtime)
    assert runtime.is_file()
    runtime.write_text(json.dumps(data), encoding="utf-8")
    runtime_state.remove_runtime_file(runtime)
    assert not runtime.exists()
