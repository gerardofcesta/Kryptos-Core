"""Wizard, traffic light and limits give one answer to one question: does it fit?"""

from __future__ import annotations

import math
import pathlib
from typing import Any

import pytest

from workspaces.local_llm_core.services import hardware_wizard as wizard
from workspaces.local_llm_core.services import memory_fit, tuning_bounds
from workspaces.local_llm_core.services import model_manager as mm

GIB = 1024**3


def _pc(vram: float, ram: float, **extra: Any) -> dict[str, Any]:
    return {"vram_total_gb": vram, "ram_total_gb": ram, "ram_free_gb": ram * 0.8, **extra}


def _bounds(vram: float, ram: float = 32, **options: Any) -> dict[str, Any]:
    gpu = {"available": vram > 0, "vramTotalGb": vram, "vramFreeGb": vram}
    options = {"heavy_meta": {}, "loaded_ollama_vram_gb": 0, **options}
    return tuning_bounds.compute_tuning_bounds(gpu=gpu, ram={"totalGb": ram, "freeGb": ram * 0.8}, **options)


# --- The formula ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "expected_gb"),
    [((28, 2, 128), 0.44), ((36, 2, 128), 0.56), ((28, 4, 128), 0.875), ((48, 8, 128), 3.0), ((64, 8, 128), 4.0)],
)
def test_cache_size_of_known_models_at_32k(shape: tuple[int, int, int], expected_gb: float) -> None:
    assert memory_fit.Geometry(*shape).kv_gb_per_1k("q8_0") * 32 == pytest.approx(expected_gb, abs=0.01)


def test_shape_is_read_from_the_installed_model() -> None:
    info: dict[str, Any] = {
        "general.architecture": "qwen2",
        "qwen2.block_count": 28,
        "qwen2.attention.head_count": 28,
        "qwen2.attention.head_count_kv": 4,
        "qwen2.embedding_length": 3584,
    }
    assert memory_fit.geometry_from_gguf(info) == (28, 4.0, 128, True)
    assert memory_fit.geometry_from_gguf({**info, "qwen2.attention.head_count_kv": [4, 0] * 14}) == (28, 2.0, 128, True)
    assert memory_fit.geometry_from_gguf({}) is None


def test_estimate_does_not_jump_between_close_sizes() -> None:
    needed = [mm.evaluate_model_fit(size, hardware=_pc(16, 32), ctx=32768)["required_gb"] for size in (6.50, 6.51)]
    assert needed[1] - needed[0] < 1.5


# --- The traffic light ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("weights", "pc", "outcome", "level"),
    [
        (4.7, _pc(8, 16), "fits", "green"),
        (4.7, _pc(6, 16), "partly", "yellow"),
        (9.3, _pc(16, 32), "fits", "green"),
        (19.8, _pc(16, 32), "partly", "yellow"),
        (43.0, _pc(8, 16), "does_not_fit", "red"),
        (2.1, _pc(0, 8), "partly", "yellow"),
        (9.0, _pc(0, 8), "does_not_fit", "red"),
        (9.0, _pc(0, 32, unified_memory=True), "fits", "green"),
        (20.0, _pc(16, 16, unified_memory=True), "does_not_fit", "red"),
        (4.7, _pc(0, 16, vram_known=False), "unknown", "unknown"),
        (4.7, {}, "unknown", "unknown"),
    ],
)
def test_three_outcomes_and_unknown(weights: float, pc: dict[str, Any], outcome: str, level: str) -> None:
    fit = mm.evaluate_model_fit(weights, hardware=pc)
    assert (fit["outcome"], fit["level"]) == (outcome, level)


@pytest.mark.parametrize("weights", [0, None, -3, math.nan, math.inf])
def test_unknown_size_is_not_a_green_light(weights: Any) -> None:
    fit = mm.evaluate_model_fit(weights, hardware=_pc(24, 64))
    assert (fit["outcome"], fit["required_gb"], fit["est_tok_s"]) == ("unknown", None, None)


@pytest.mark.parametrize("vram", [0, 4, 8, 16, 24, 48])
def test_catalogue_label_and_light_agree(tmp_path: pathlib.Path, vram: float) -> None:
    catalogue = mm.get_annotated_model_catalog(
        models_dir=tmp_path,
        gpu={"vramTotalGb": vram},
        ram={"totalGb": 32, "freeGb": 26},
        disk={"freeGb": 500},
        ollama_tags=[],
    )
    label = {"fits": "optimal", "partly": "tight", "does_not_fit": "too_large"}
    for entry in catalogue["models"]:
        assert entry["fits_hardware"] == label[entry["hardware_fit"]["outcome"]], entry["id"]


# --- The limits ----------------------------------------------------------------------------------


@pytest.mark.parametrize("weights", [2.1, 4.7, 9.3, 19.8, 43.0])
@pytest.mark.parametrize("vram", [4, 6, 8, 12, 16, 24, 48])
def test_limits_and_light_agree(weights: float, vram: float) -> None:
    limits = _bounds(vram, model_weights_gb=weights)
    for ctx in (2048, 8192, 32768):
        green = mm.evaluate_model_fit(weights, hardware=_pc(vram, 32), ctx=ctx)["outcome"] == "fits"
        assert green == (limits["model_fits"] and ctx <= limits["fast_ctx"]["max_safe"])


@pytest.mark.parametrize(("weights", "vram", "outcome"), [(43, 8, "does_not_fit"), (17, 4, "partly")])
def test_limits_say_when_the_model_does_not_fit(weights: float, vram: float, outcome: str) -> None:
    limits = _bounds(vram, model_weights_gb=weights)
    assert (limits["model_fits"], limits["outcome"]) == (False, outcome)


def test_limits_say_when_the_card_memory_is_unknown() -> None:
    limits = tuning_bounds.compute_tuning_bounds(
        model_weights_gb=4.7,
        gpu={"available": True, "vramTotalGb": 0, "vramKnown": False},
        ram={"totalGb": 32, "freeGb": 20},
        heavy_meta={},
    )
    assert (limits["outcome"], limits["model_fits"]) == ("unknown", None)


def test_heavy_engine_is_not_declared_safe_on_a_small_computer() -> None:
    assert _bounds(0, ram=4)["heavy_ram_limit_gb"]["fits"] is False
    assert _bounds(16, ram=64)["heavy_ram_limit_gb"]["fits"] is True


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """An Ollama with `seven` loaded next to `other`, on a 16 GB card."""
    shape = {
        "general.architecture": "q",
        "q.block_count": 28,
        "q.attention.head_count": 28,
        "q.attention.head_count_kv": 4,
        "q.embedding_length": 3584,
    }
    replies: dict[str, Any] = {
        "/api/ps": {"models": [{"name": "seven:latest", "size_vram": 6 * GIB}, {"name": "other:1", "size_vram": GIB}]},
        "/api/tags": {"models": [{"name": "seven:latest", "size": 5 * GIB}, {"name": "other:1", "size": GIB}]},
        "/api/show": {"model_info": shape, "details": {"parameter_size": "7.6B"}},
    }

    def answer(_host: str, _port: int, _method: str, path: str, **_: Any) -> tuple[bool, int, Any, None]:
        return path in replies, 200, replies.get(path), None

    monkeypatch.setattr(tuning_bounds, "_http_json", answer)
    monkeypatch.setattr(tuning_bounds, "get_gpu_telemetry", lambda: {"vramTotalGb": 16.0, "vramFreeGb": 7.0})
    monkeypatch.setattr(tuning_bounds, "get_ram_telemetry", lambda: {"totalGb": 32.0, "freeGb": 20.0})
    monkeypatch.setenv("LOCAL_FAST_MODEL", "seven")
    return replies


def test_loaded_model_is_counted_once(engine: dict[str, Any]) -> None:
    budget = tuning_bounds.compute_tuning_bounds(heavy_meta={})["budget"]
    assert (budget["model_name"], budget["model_weights_gb"], budget["weights_known"]) == ("seven:latest", 5.0, True)
    assert budget["geometry_known"] is True
    assert budget["used_by_others_gb"] == 3.0
    assert budget["other_models_gb"] == 1.0
    assert budget["usable_vram_gb"] == pytest.approx(16 - 3.0 - 0.8)


def test_the_caller_chooses_the_model(engine: dict[str, Any]) -> None:
    budget = tuning_bounds.compute_tuning_bounds(model="other:1", heavy_meta={})["budget"]
    assert (budget["model_name"], budget["model_weights_gb"], budget["used_by_others_gb"]) == ("other:1", 1.0, 8.0)
    alias = tuning_bounds.compute_tuning_bounds(model="local-fast", heavy_meta={})["budget"]
    assert alias["model_name"] == "seven:latest"


def test_model_not_installed_is_an_estimate(engine: dict[str, Any]) -> None:
    budget = tuning_bounds.compute_tuning_bounds(model="qwen3:14b", heavy_meta={})["budget"]
    assert (budget["model_name"], budget["model_weights_gb"], budget["weights_known"]) == ("qwen3:14b", 9.3, False)


def test_engine_off_is_an_estimate(engine: dict[str, Any]) -> None:
    engine.clear()
    budget = tuning_bounds.compute_tuning_bounds(heavy_meta={})["budget"]
    assert (budget["model_name"], budget["weights_known"]) == (None, False)


# --- The wizard ----------------------------------------------------------------------------------


@pytest.mark.parametrize("vram", [0, 4, 6, 8, 12, 16, 24, 48])
@pytest.mark.parametrize("ram", [2, 4, 8, 16, 32, 64])
def test_wizard_recommends_only_what_can_be_downloaded_and_fits(vram: float, ram: float) -> None:
    advice = wizard.recommend_hardware_profile(vram, ram)
    plan = wizard.compute_hardware_tier_plan(vram, ram)
    tags = {e["ollama_tag"]: e for e in mm.load_model_catalog() if e["backend"] == "ollama" and e["role"] != "embeddings"}
    fast = advice["recommended_models"]["fast"]
    assert plan["recommended_model"] == fast
    if fast is None:
        assert advice["note"] and "LOCAL_FAST_MODEL" not in advice["env_overrides"]
        assert plan["oom_safe"] is False
        return
    kv = advice["env_overrides"]["OLLAMA_KV_CACHE_TYPE"]
    # A card too small for a whole model is said in the note, and the model runs partly from the RAM.
    on_card = vram and "too small" not in (advice["note"] or "")
    for name in (fast, advice["recommended_models"]["balanced"]):
        weights = tags[name]["disk_required_gb"]
        fit = mm.evaluate_model_fit(weights, hardware=_pc(vram, ram), ctx=advice["num_ctx"], kv_quant=kv)
        assert fit["outcome"] == ("fits" if on_card else "partly")


@pytest.mark.parametrize(
    ("vram", "ram", "model", "ctx"),
    [
        (0, 8, "qwen3:4b-instruct-2507-q4_K_M", 4096),
        (0, 16, "qwen3:4b-instruct-2507-q4_K_M", 8192),
        (4, 16, "qwen3:4b-instruct-2507-q4_K_M", 8192),
        (6, 16, "qwen3:4b-instruct-2507-q4_K_M", 32768),
        (8, 16, "qwen2.5:7b-instruct-q4_K_M", 24576),
        (12, 32, "qwen3:14b", 8192),
        (16, 32, "qwen3:14b", 32768),
        (24, 64, "qwen2.5:32b-instruct-q4_K_M", 8192),
        (48, 128, "qwen2.5:32b-instruct-q4_K_M", 32768),
    ],
)
def test_wizard_for_common_computers(vram: float, ram: float, model: str, ctx: int) -> None:
    advice = wizard.recommend_hardware_profile(vram, ram)
    assert (advice["recommended_models"]["fast"], advice["num_ctx"]) == (model, ctx)


def test_large_model_with_short_context_comes_with_an_alternative() -> None:
    assert wizard.recommend_hardware_profile(24, 64)["alternatives"] == [{"model": "qwen3:14b", "num_ctx": 32768}]


@pytest.mark.parametrize(("ram", "model"), [(16, "qwen2.5:7b-instruct-q4_K_M"), (32, "qwen3:14b"), (64, "qwen2.5:32b-instruct-q4_K_M")])
def test_unified_memory_is_counted_once(ram: float, model: str) -> None:
    advice = wizard.recommend_hardware_profile(ram * 0.7, ram, unified_memory=True)
    assert advice["heavy_moe_enabled"] is False
    assert advice["recommended_models"] == {"fast": model, "balanced": model, "heavy": None}


def test_unknown_card_memory_is_said() -> None:
    advice = wizard.recommend_hardware_profile(0, 32, gpu_name="Some card", vram_known=False)
    assert advice["vram_known"] is False
    assert "video memory" in advice["note"]


@pytest.mark.parametrize("variable", ["KRYPTOS_MODELS_DIR", "LOCAL_LLM_MODELS_DIR"])
def test_refused_folder_is_a_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, variable: str) -> None:
    monkeypatch.delenv("KRYPTOS_MODELS_DIR", raising=False)
    monkeypatch.setenv(variable, str(tmp_path / "models"))
    assert wizard.recommend_hardware_profile(16, 32)["local_llm_models_dir"] == str((tmp_path / "models").resolve())
    monkeypatch.setenv(variable, pathlib.Path(tmp_path.anchor).as_posix())
    assert "root" in wizard.recommend_hardware_profile(16, 32)["models_dir_warning"]
