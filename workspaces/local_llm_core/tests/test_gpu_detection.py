"""The card that matters is the one with the most memory, and an unreadable size is not zero."""

from __future__ import annotations

import pathlib
import types
from typing import Any

import pytest

from workspaces.local_llm_core import engine_runner
from workspaces.local_llm_core.services import hardware_wizard, telemetry

TWO_CARDS = {
    "engine": "T400, 4096, 4000, 40, 50, 1\nRTX 3090, 24576, 24000, 41, 51, 2\n",
    "telemetry": "T400, 96, 4000, 4096, 40, 50, 1\nRTX 3090, 576, 24000, 24576, 41, 51, 2\n",
}


def _fake_smi(monkeypatch: pytest.MonkeyPatch, module: Any, stdout: str) -> None:
    monkeypatch.setattr(module.shutil, "which", lambda name: name if name == "nvidia-smi" else None)
    monkeypatch.setattr(
        module.subprocess, "run", lambda cmd, **_: types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")
    )


def test_two_nvidia_cards_use_the_larger_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_smi(monkeypatch, engine_runner, TWO_CARDS["engine"])
    probed = engine_runner._probe_nvidia_cuda()
    assert probed is not None
    assert (probed["gpu_name"], probed["vram_total_gb"], probed["vram_known"]) == ("RTX 3090", 24.0, True)
    specs = hardware_wizard.detect_hardware_specs()
    assert (specs["gpu_name"], specs["vram_gb"]) == ("RTX 3090", 24.0)

    _fake_smi(monkeypatch, telemetry, TWO_CARDS["telemetry"])
    live = telemetry.get_gpu_telemetry()
    assert (live["name"], live["vramTotalGb"], live["tempC"]) == ("RTX 3090", 24.0, 41.0)


def test_unreadable_memory_is_reported_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_smi(monkeypatch, engine_runner, "NVIDIA GB10, [N/A], [N/A], 40, 10, 1\n")
    probed = engine_runner._probe_nvidia_cuda()
    assert probed is not None and probed["vram_known"] is False
    _fake_smi(monkeypatch, telemetry, "NVIDIA GB10, [N/A], [N/A], [N/A], 40, 10, 1\n")
    assert telemetry.get_gpu_telemetry()["vramKnown"] is False


def test_dedicated_amd_card_wins_over_the_integrated_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    for card, size in (("card0", 2**29), ("card1", 16 * 2**30)):
        device = tmp_path / card / "device"
        device.mkdir(parents=True)
        (device / "mem_info_vram_total").write_text(str(size))
        (device / "mem_info_vram_used").write_text("0")
    monkeypatch.setattr(engine_runner.shutil, "which", lambda _: None)
    probed = engine_runner._probe_amd_rocm(tmp_path)
    assert probed is not None and probed["vram_total_gb"] == 16.0

    out = '{"card0": {"VRAM Total Memory (B)": "536870912"}, "card1": {"VRAM Total Memory (B)": "17179869184"}}'
    monkeypatch.setattr(engine_runner.shutil, "which", lambda name: name)
    monkeypatch.setattr(
        engine_runner.subprocess, "run", lambda cmd, **_: types.SimpleNamespace(returncode=0, stdout=out, stderr="")
    )
    probed = engine_runner._probe_amd_rocm(tmp_path / "none")
    assert probed is not None and (probed["gpu_name"], probed["vram_total_gb"]) == ("AMD ROCm (card1)", 16.0)


def test_windows_card_without_nvidia_tools_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_runner, "_probe_nvidia_cuda", lambda: None)
    monkeypatch.setattr(
        engine_runner,
        "_read_windows_adapters",
        lambda: [("Intel(R) UHD Graphics", 2**27), ("AMD Radeon RX 7800 XT", 16 * 2**30)],
    )
    hw = engine_runner.detect_hardware_profile(platform_name="win32")
    assert (hw["gpu_name"], hw["gpu_backend"], hw["vram_total_gb"]) == ("AMD Radeon RX 7800 XT", "rocm", 16.0)
    assert hw["vram_free_known"] is False

    monkeypatch.setattr(engine_runner, "_read_windows_adapters", lambda: [("Intel(R) UHD Graphics", 2**27)])
    assert engine_runner.detect_hardware_profile(platform_name="win32")["gpu_backend"] == "cpu"
