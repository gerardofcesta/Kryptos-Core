"""Layer 1 deterministic mathematical safety bounds for Kryptos Core tuning sliders."""

from __future__ import annotations

import json
import math
import pathlib
import re
import sys
from typing import Any, NamedTuple

from ..cloud_guard import local_entries
from ..config import OLLAMA_HOST, OLLAMA_PORT, PROJECT_ROOT
from ..engine.coordinator import get_gateway_coordinator
from . import memory_fit
from .model_manager import load_model_catalog
from .telemetry import (
    _http_json,
    get_gpu_telemetry,
    get_ram_telemetry,
    read_active_heavy_model,
)

FAST_CTX_STEPS = memory_fit.CTX_STEPS


def snap_ctx_nearest(raw_ctx: int, *, min_val: int = 2048, max_val: int = 131072) -> int:
    """Clamp and snap an arbitrary integer context size to the nearest discrete step in [min_val, max_val]."""
    valid = [s for s in FAST_CTX_STEPS if min_val <= s <= max_val]
    if not valid:
        return min_val
    return min(valid, key=lambda s: (abs(s - raw_ctx), s))


def _try_colibri_geometry(heavy_meta: dict[str, Any] | None) -> dict[str, Any]:
    """
    Optionally inspect Colibri `resource_plan.py` and active model `config.json`
    with deterministic fallback when running standalone without engine files.
    """
    result: dict[str, Any] = {
        "colibri_planner_used": False,
        "layers": 64,
        "kv_heads": 8,
        "head_dim": 128,
        "max_context": 65536,
        "vk_pool_gb": 1.5,
    }
    colibri_dir = PROJECT_ROOT / "engines" / "colibri"
    resource_plan_py = colibri_dir / "resource_plan.py"
    if resource_plan_py.is_file():
        colibri_str = str(colibri_dir)
        inserted = False
        try:
            if colibri_str not in sys.path:
                sys.path.insert(0, colibri_str)
                inserted = True
            import resource_plan  # type: ignore[import-not-found]

            if hasattr(resource_plan, "vk_fit_pools"):
                pools = resource_plan.vk_fit_pools()
                if isinstance(pools, dict) and pools:
                    total_pool_bytes = sum(int(v) for v in pools.values() if isinstance(v, (int, float)))
                    if total_pool_bytes > 0:
                        result["vk_pool_gb"] = round(max(1.0, total_pool_bytes / float(1024**3)), 2)
                result["colibri_planner_used"] = True
        except Exception:
            pass
        finally:
            if inserted:
                try:
                    sys.path.remove(colibri_str)
                except ValueError:
                    pass

    if isinstance(heavy_meta, dict) and heavy_meta.get("colibriDir"):
        raw_dir = pathlib.Path(str(heavy_meta["colibriDir"]))
        if not raw_dir.is_absolute():
            raw_dir = PROJECT_ROOT / raw_dir
        cfg_file = raw_dir / "config.json"
        if cfg_file.is_file():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8", errors="replace"))
                text_cfg = cfg.get("text_config") if isinstance(cfg.get("text_config"), dict) else cfg
                if isinstance(text_cfg, dict):
                    layers = int(text_cfg.get("num_hidden_layers") or result["layers"])
                    kv_heads = int(text_cfg.get("num_key_value_heads") or result["kv_heads"])
                    head_dim = int(
                        text_cfg.get("head_dim")
                        or (
                            int(text_cfg.get("hidden_size", 4096))
                            // max(1, int(text_cfg.get("num_attention_heads", 32)))
                        )
                    )
                    max_pos = int(text_cfg.get("max_position_embeddings") or result["max_context"])
                    result["layers"] = max(1, layers)
                    result["kv_heads"] = max(1, kv_heads)
                    result["head_dim"] = max(32, head_dim)
                    result["max_context"] = max(4096, min(131072, max_pos))
                    result["colibri_planner_used"] = True
            except Exception:
                pass

    return result


class _Subject(NamedTuple):
    """The model the limits are about."""

    name: str | None
    weights_gb: float
    weights_known: bool
    geometry: memory_fit.Geometry
    loaded_gb: float = 0.0
    other_models_gb: float = 0.0


def _ollama(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    ok, _, data, _ = _http_json(OLLAMA_HOST, OLLAMA_PORT, method, path, timeout=0.6, body=body)
    return data if ok and isinstance(data, dict) else {}


def _full_name(name: str) -> str:
    return (name if ":" in name.rpartition("/")[2] else f"{name}:latest").lower()


def _find_subject(wanted: str | None, default_params_b: float) -> _Subject:
    """The requested model, else the one in memory, else the one `local-fast` stands for."""
    loaded = {
        _full_name(str(item.get("name"))): int(item.get("size_vram") or 0) / 1024**3
        for item in local_entries(_ollama("GET", "/api/ps"))
    }
    installed = {
        _full_name(str(item.get("name"))): int(item.get("size") or 0) / 1024**3
        for item in local_entries(_ollama("GET", "/api/tags"))
    }
    coord = get_gateway_coordinator()
    if wanted:
        name = _full_name(coord.resolve_model(wanted).concrete_model)
    elif loaded:
        name = max(loaded, key=lambda key: loaded[key])
    else:
        name = _full_name(coord.resolve_model("local-fast").concrete_model)
        if name not in installed:
            return _estimated_subject(None, default_params_b * memory_fit.WEIGHTS_GB_PER_B_PARAMS)

    others_gb = round(sum(size for key, size in loaded.items() if key != name), 2)
    if installed.get(name, 0) <= 0:
        subject = _estimated_subject(name, _guess_weights_gb(name, default_params_b))
        return subject._replace(loaded_gb=loaded.get(name, 0.0), other_models_gb=others_gb)
    weights_gb = round(installed[name], 2)
    info = _ollama("POST", "/api/show", {"model": name}).get("model_info")
    geometry = memory_fit.geometry_from_gguf(info) if isinstance(info, dict) else None
    return _Subject(
        name,
        weights_gb,
        True,
        geometry or memory_fit.geometry_from_weights(weights_gb),
        round(loaded.get(name, 0.0), 2),
        others_gb,
    )


def _estimated_subject(name: str | None, weights_gb: float) -> _Subject:
    return _Subject(name, round(weights_gb, 2), False, memory_fit.geometry_from_weights(weights_gb))


def _guess_weights_gb(name: str, default_params_b: float) -> float:
    for entry in load_model_catalog():
        if entry.get("ollama_tag") and _full_name(str(entry["ollama_tag"])) == name:
            return float(entry["disk_required_gb"])
    size = re.search(r"(?<![a-z0-9.])(\d+(?:\.\d+)?)b(?![a-z0-9])", name)
    return (float(size[1]) if size else default_params_b) * memory_fit.WEIGHTS_GB_PER_B_PARAMS


def compute_tuning_bounds(
    *,
    model_params_b: float | None = None,
    model_weights_gb: float | None = None,
    kv_quant: str = "q8_0",
    current_colibri_ram_gb: float | None = None,
    gpu: dict[str, Any] | None = None,
    ram: dict[str, Any] | None = None,
    heavy_meta: dict[str, Any] | None = None,
    loaded_ollama_vram_gb: float | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """
    Compute Layer 1 deterministic mathematical safety bounds for Fast `num_ctx`,
    Heavy MoE `ramLimitGb`, and Heavy `ctx`, enforcing strict OS safety reserves.
    """
    gpu_data = gpu if gpu is not None else get_gpu_telemetry()
    ram_data = ram if ram is not None else get_ram_telemetry()
    active_heavy = heavy_meta if heavy_meta is not None else read_active_heavy_model()
    colibri_geom = _try_colibri_geometry(active_heavy)

    vram_total_gb = max(
        0.0,
        float(gpu_data.get("vramTotalGb") or gpu_data.get("memoryTotalGb") or 0.0),
    )
    vram_free_gb = max(
        0.0,
        float(gpu_data.get("vramFreeGb") or gpu_data.get("memoryFreeGb") or 0.0),
    )
    ram_total_gb = max(0.0, float(ram_data.get("totalGb") or 0.0))
    ram_free_gb = max(0.0, float(ram_data.get("freeGb") or 0.0))

    unified = bool(gpu_data.get("unifiedMemory"))
    memory = memory_fit.describe_memory(
        vram_total_gb,
        ram_total_gb,
        unified=unified,
        vram_known=bool(gpu_data.get("vramKnown", True)),
    )
    os_vram_reserve_gb = memory_fit.video_margin_gb(vram_total_gb)
    if unified:
        vram_total_gb, os_vram_reserve_gb = memory.video_gb, memory.margin_gb
    os_ram_reserve_gb = memory_fit.ram_margin_gb(ram_total_gb)

    default_params_b = next((b for vram, b in ((20.0, 27.0), (11.0, 14.0), (5.5, 7.0)) if vram_total_gb >= vram), 3.0)
    if model_weights_gb or model_params_b:
        weights = float(model_weights_gb or float(model_params_b or 0) * memory_fit.WEIGHTS_GB_PER_B_PARAMS)
        params_b = float(model_params_b or weights / memory_fit.WEIGHTS_GB_PER_B_PARAMS)
        subject = _Subject(model, round(weights, 2), False, memory_fit.geometry_from_params(params_b))
    elif gpu is None:
        subject = _find_subject(model, default_params_b)
    else:
        subject = _estimated_subject(model, default_params_b * memory_fit.WEIGHTS_GB_PER_B_PARAMS)
    if loaded_ollama_vram_gb is not None:
        subject = subject._replace(loaded_gb=max(0.0, float(loaded_ollama_vram_gb)))

    # The model we are sizing gives its own memory back; everything else that is in use stays there.
    used_gb = vram_total_gb - vram_free_gb if vram_free_gb > 0 or gpu_data.get("vramUsedGb") else 0.0
    used_by_others_gb = round(max(0.0, used_gb - subject.loaded_gb), 2) if vram_total_gb > 0 else 0.0
    taken_gb = max(os_vram_reserve_gb, used_by_others_gb + memory_fit.ENGINE_BUFFERS_GB)
    usable_vram_gb = round(max(0.0, vram_total_gb - taken_gb), 2)
    usable_ram_gb = round(min(memory.system_gb, ram_free_gb) if ram_free_gb > 0.0 else memory.system_gb, 2)

    norm_kv_quant = (kv_quant or "q8_0").strip().lower()
    if norm_kv_quant not in memory_fit.KV_BYTES:
        norm_kv_quant = "q8_0"
    geometry = subject.geometry
    floor_ctx = FAST_CTX_STEPS[0]
    margin_gb = taken_gb if vram_total_gb > 0.0 else memory_fit.ENGINE_BUFFERS_GB
    needed = memory_fit.needed_gb(subject.weights_gb, geometry, floor_ctx, norm_kv_quant, margin_gb)
    outcome = memory_fit.judge(needed, memory._replace(video_gb=vram_total_gb, system_gb=usable_ram_gb))
    # Without a card the memory of the computer is the only one there is.
    model_fits = None if outcome == "unknown" else outcome == ("fits" if vram_total_gb > 0.0 else "partly")

    kv_budget_vram_gb = round(max(0.0, usable_vram_gb - subject.weights_gb), 2)
    if vram_total_gb > 0.0:
        cap, share = 131072, 0.72
        ctx_budget_gb = vram_total_gb - taken_gb - subject.weights_gb
    else:
        cap, share = 32768, 0.60
        ctx_budget_gb = usable_ram_gb - subject.weights_gb - margin_gb
    max_fast_ctx = memory_fit.largest_ctx(ctx_budget_gb, geometry, norm_kv_quant, cap=cap) or floor_ctx
    rec_cap = max_fast_ctx if vram_total_gb > 0.0 else min(8192, max_fast_ctx)
    rec_fast_ctx = memory_fit.largest_ctx(ctx_budget_gb * share, geometry, norm_kv_quant, cap=rec_cap) or floor_ctx
    if vram_total_gb > 0.0 and rec_fast_ctx == max_fast_ctx > 4096:
        rec_fast_ctx = FAST_CTX_STEPS[FAST_CTX_STEPS.index(max_fast_ctx) - 1]

    colibri_running_gb = max(0.0, float(current_colibri_ram_gb or 0.0))
    vk_host_pool_gb = float(colibri_geom["vk_pool_gb"])
    ram_ceiling_gb = max(0.0, ram_total_gb - os_ram_reserve_gb - vk_host_pool_gb)
    avail_for_heavy_gb = min(
        ram_ceiling_gb,
        max(0.0, usable_ram_gb + colibri_running_gb - vk_host_pool_gb),
    )
    max_safe_ram = max(4, math.floor(avail_for_heavy_gb))
    rec_ram = max(4, min(max_safe_ram, round(max_safe_ram * 0.75)))
    hard_max_ram = max(max_safe_ram, min(128, max(32, round(ram_total_gb) if ram_total_gb > 0 else 64)))

    heavy_geometry = memory_fit.Geometry(
        int(colibri_geom["layers"]), int(colibri_geom["kv_heads"]), int(colibri_geom["head_dim"])
    )
    heavy_trunk_vram_gb = 3.5 if vram_total_gb >= 8.0 else 0.0
    heavy_kv_budget_gb = (
        max(0.0, usable_vram_gb - heavy_trunk_vram_gb)
        if vram_total_gb > 0.0
        else max(0.0, avail_for_heavy_gb - float(max_safe_ram))
    )
    heavy_cap = int(colibri_geom["max_context"])
    max_heavy_ctx = (
        memory_fit.largest_ctx(heavy_kv_budget_gb, heavy_geometry, norm_kv_quant, cap=heavy_cap) or floor_ctx
    )
    heavy_cap = min(32768, max_heavy_ctx)
    rec_heavy_ctx = (
        memory_fit.largest_ctx(heavy_kv_budget_gb * 0.65, heavy_geometry, norm_kv_quant, cap=heavy_cap) or floor_ctx
    )
    if rec_heavy_ctx == max_heavy_ctx and max_heavy_ctx > 8192:
        idx = FAST_CTX_STEPS.index(max_heavy_ctx)
        rec_heavy_ctx = FAST_CTX_STEPS[max(0, idx - 1)]

    coord = get_gateway_coordinator()
    tuning_state = coord.get_tuning_state()

    return {
        "ok": True,
        "layer": "layer1_math",
        "outcome": outcome,
        "model_fits": model_fits,
        "fast_ctx": {
            "min": 2048,
            "recommended": rec_fast_ctx,
            "max_safe": max_fast_ctx,
            "active": tuning_state.get("fast_num_ctx"),
            "steps": list(FAST_CTX_STEPS),
            "zones": {
                "green_max": rec_fast_ctx,
                "amber_max": max_fast_ctx,
                "hard_max": 131072,
            },
        },
        "heavy_ram_limit_gb": {
            "min": 4,
            "recommended": rec_ram,
            "max_safe": max_safe_ram,
            "fits": avail_for_heavy_gb >= 4,
            "active": tuning_state.get("heavy_ram_limit_gb"),
            "zones": {
                "green_max": rec_ram,
                "amber_max": max_safe_ram,
                "hard_max": hard_max_ram,
            },
        },
        "heavy_ctx": {
            "min": 2048,
            "recommended": rec_heavy_ctx,
            "max_safe": max_heavy_ctx,
            "active": tuning_state.get("heavy_ctx"),
            "steps": list(FAST_CTX_STEPS),
            "zones": {
                "green_max": rec_heavy_ctx,
                "amber_max": max_heavy_ctx,
                "hard_max": 131072,
            },
        },
        "budget": {
            "vram_total_gb": round(vram_total_gb, 2),
            "vram_free_gb": round(vram_free_gb, 2),
            "ram_total_gb": round(ram_total_gb, 2),
            "ram_free_gb": round(ram_free_gb, 2),
            "os_vram_reserve_gb": os_vram_reserve_gb,
            "os_ram_reserve_gb": os_ram_reserve_gb,
            "usable_vram_gb": usable_vram_gb,
            "usable_ram_gb": usable_ram_gb,
            "used_by_others_gb": used_by_others_gb,
            "other_models_gb": subject.other_models_gb,
            "model_name": subject.name,
            "model_params_b": round(subject.weights_gb / memory_fit.WEIGHTS_GB_PER_B_PARAMS, 2),
            "model_weights_gb": subject.weights_gb,
            "weights_known": subject.weights_known,
            "geometry_known": geometry.known,
            "kv_quant": norm_kv_quant,
            "kv_gb_per_1k": round(geometry.kv_gb_per_1k(norm_kv_quant), 4),
            "heavy_kv_gb_per_1k": round(heavy_geometry.kv_gb_per_1k(norm_kv_quant), 4),
            "kv_budget_vram_gb": kv_budget_vram_gb,
            "vk_host_pool_gb": vk_host_pool_gb,
            "colibri_planner_used": bool(colibri_geom["colibri_planner_used"]),
        },
    }
