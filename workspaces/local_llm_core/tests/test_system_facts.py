"""What the program says about this computer: ports, disk, hardware, engine commands."""

from __future__ import annotations

import pathlib
import types
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workspaces.local_llm_core.engine import coordinator
from workspaces.local_llm_core.routes import telemetry as telemetry_routes
from workspaces.local_llm_core.services import model_manager, telemetry, tuning_advisor, tuning_bounds


def test_ollama_port_comes_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []

    def fake_http(host: str, port: int, *args: Any, **kwargs: Any) -> tuple[bool, int, Any, str | None]:
        seen.append(port)
        return False, 0, None, None

    for module in (model_manager, tuning_bounds):
        monkeypatch.setattr(module, "_http_json", fake_http)
        monkeypatch.setattr(module, "OLLAMA_PORT", 8913, raising=False)
    model_manager.get_annotated_model_catalog(gpu={}, ram={}, disk={})
    tuning_bounds._ollama("GET", "/api/ps")
    assert set(seen) == {8913}


def test_free_space_is_read_where_the_models_are(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    seen: list[str] = []

    def fake_usage(path: Any) -> types.SimpleNamespace:
        seen.append(str(path))
        return types.SimpleNamespace(total=100 * 2**30, free=40 * 2**30, used=60 * 2**30)

    monkeypatch.setenv("KRYPTOS_MODELS_DIR", str(tmp_path / "not" / "created" / "yet"))
    monkeypatch.setattr(telemetry.shutil, "disk_usage", fake_usage)
    assert telemetry.get_disk_telemetry()["freeGb"] == 40.0
    assert seen == [str(tmp_path)]


def test_config_describes_this_computer_and_this_port(monkeypatch: pytest.MonkeyPatch) -> None:
    async def snapshot() -> dict[str, Any]:
        return {"gpu": {"available": True, "name": "Card X", "vramTotalGb": 12.0}, "ram": {"totalGb": 32.0}}

    monkeypatch.setattr(telemetry_routes, "async_get_full_telemetry", snapshot)
    monkeypatch.setattr(telemetry_routes, "get_active_runtime_info", lambda: {"port": 8903})
    app = FastAPI()
    app.include_router(telemetry_routes.router)
    body = TestClient(app).get("/api/system/config").json()
    assert body["unifiedOpenAIUrl"] == "http://127.0.0.1:8903/v1"
    assert "Example" not in str(body)
    assert body["hardware"]["gpu"] == {"model": "Card X", "vramTotalMb": 12288}
    assert body["hardware"]["ram"] == {"totalGb": 32.0}


@pytest.mark.parametrize("field", ["force", "restart"])
@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_engine_switches_accept_only_real_booleans(monkeypatch: pytest.MonkeyPatch, field: str, value: object) -> None:
    def must_not_run(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("an engine command was started")

    monkeypatch.setattr(coordinator.subprocess, "run", must_not_run)
    monkeypatch.setattr(coordinator.subprocess, "Popen", must_not_run)
    status, body = coordinator.execute_engine_action(
        {"action": "stop_all", field: value}
    )
    assert (status, field in body["error"]) == (422, True)


def test_advisor_survives_infinite_numbers() -> None:
    bounds = tuning_bounds.compute_tuning_bounds(
        gpu={"vramTotalGb": 8}, ram={"totalGb": 16}, heavy_meta={}, loaded_ollama_vram_gb=0
    )
    clamped, _, _ = tuning_advisor.clamp_recommendations_to_bounds(
        {"fast_ctx": float("inf"), "heavy_ctx": float("nan")}, bounds
    )
    assert clamped["fast_ctx"] == bounds["fast_ctx"]["recommended"]


def test_shutdown_without_powershell_also_closes_the_program(monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[bool] = []
    runner = types.SimpleNamespace(stop_all=lambda: (200, {"output": "stopped"}))
    monkeypatch.setattr(coordinator, "_should_use_python_runner", lambda *_: True)
    monkeypatch.setattr(coordinator, "_close_this_program_soon", lambda: closed.append(True), raising=False)
    monkeypatch.setattr("workspaces.local_llm_core.engine_runner.get_python_engine_runner", lambda: runner)
    status, _ = coordinator.execute_engine_action({"action": "shutdown_app"})
    assert (status, closed) == (200, [True])
