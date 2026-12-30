"""Engine lock and switch between Ollama and Colibri: loopback only, no KV cache on disk, one command at a time."""

from __future__ import annotations

import contextlib
import pathlib
import subprocess
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from workspaces.local_llm_core.engine import coordinator, tier_switcher
from workspaces.local_llm_core.engine.tier_switcher import EngineCoordinator, TierSwitcher


@pytest.fixture()
def switcher(tmp_path: pathlib.Path) -> TierSwitcher:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "start-llm.ps1").write_text("", encoding="utf-8")
    return TierSwitcher(project_root=tmp_path, coordinator=EngineCoordinator(tmp_path / "engine.lock"))


@pytest.fixture()
def started(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Commands that would have been started; no engine is touched."""
    calls: list[dict[str, Any]] = []

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append({"cmd": cmd, "env": kwargs["env"]})
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(tier_switcher.subprocess, "run", run)
    monkeypatch.setattr(tier_switcher, "_resolve_pwsh", lambda: "pwsh")
    monkeypatch.setattr(TierSwitcher, "check_health", lambda _self, _tier: False)
    return calls


def test_addresses_outside_this_computer_are_replaced(tmp_path: pathlib.Path) -> None:
    switcher = TierSwitcher(project_root=tmp_path, ollama_host="8.8.8.8", heavy_host="example.com")
    assert (switcher.ollama_host, switcher.heavy_host) == ("127.0.0.1", "127.0.0.1")
    with pytest.raises(tier_switcher.TierInferenceError):
        switcher._http_request("8.8.8.8", 80, "GET", "/")


def test_heavy_engine_never_saves_its_cache_and_leaves_memory(switcher: TierSwitcher, started: list[dict[str, Any]]) -> None:
    ok, message = switcher.ensure_tier("heavy", "ephemeral", ram_limit_gb=99)
    assert ok, message
    command = started[0]["cmd"]
    assert command[command.index("-Mode") + 1] == "heavy"
    assert command[command.index("-RamLimitGB") + 1] == "12"
    assert started[0]["env"]["KVSAVE"] == "0"
    assert started[0]["env"]["OLLAMA_NO_CLOUD"] == "1"


def test_nothing_starts_when_the_engine_is_already_on(
    switcher: TierSwitcher, started: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(TierSwitcher, "check_health", lambda _self, tier: tier == "fast")
    assert switcher.ensure_tier("fast", "ephemeral")[0]
    assert not switcher.ensure_tier("other", "ephemeral")[0]
    assert started == []


def test_lock_is_reentrant_and_keeps_others_out(tmp_path: pathlib.Path) -> None:
    lock_file = tmp_path / "engine.lock"
    first, other_program = EngineCoordinator(lock_file), EngineCoordinator(lock_file)
    refused: list[bool] = []

    def try_other() -> None:
        try:
            with other_program.acquire(timeout=0.2):
                refused.append(False)
        except TimeoutError:
            refused.append(True)

    with first.acquire(timeout=2.0), first.acquire(timeout=2.0):
        thread = threading.Thread(target=try_other)
        thread.start()
        thread.join()
    with other_program.acquire(timeout=2.0):
        pass
    assert refused == [True]


def test_a_second_engine_command_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.contextmanager
    def busy() -> Iterator[None]:
        raise TimeoutError("lock")
        yield

    monkeypatch.setattr(coordinator, "acquire_engine_lock", busy)
    status, body = coordinator.execute_engine_action({"action": "start_heavy"})
    assert (status, body["ok"]) == (409, False)
