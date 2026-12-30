"""Hardware profile auto-detector and portable configuration wizard."""

from __future__ import annotations

import ctypes
import math
import os
import pathlib
import re
import sys
from typing import Any, NamedTuple

from ..config import PROJECT_ROOT
from . import memory_fit
from .telemetry import get_disk_telemetry

_SENSITIVE_DIR_PARTS = frozenset({".ssh", ".gnupg", ".aws", ".kube", ".azure", ".docker"})


def _is_same_or_child(candidate: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        c = pathlib.Path(os.path.normcase(os.path.normpath(str(candidate.resolve()))))
        p = pathlib.Path(os.path.normcase(os.path.normpath(str(parent.resolve()))))
        return c == p or c.is_relative_to(p)
    except Exception:
        return False


def validate_models_dir_path(raw_path: str | pathlib.Path) -> pathlib.Path:
    """
    Validate an external `KRYPTOS_MODELS_DIR` location for portable safety:
    rejects traversal, UNC paths, `%APPDATA%` / `%LOCALAPPDATA%`, system dirs, and repo workspaces.
    """
    raw_str = str(raw_path).strip()
    if not raw_str:
        raise ValueError("KRYPTOS_MODELS_DIR path cannot be empty.")
    if raw_str.startswith("\\\\") or raw_str.startswith("//"):
        raise PermissionError("UNC/network paths are not allowed for KRYPTOS_MODELS_DIR.")
    parts = [p for p in re.split(r"[\\/]+", raw_str) if p]
    if ".." in parts:
        raise PermissionError("Path traversal ('..') is not allowed in KRYPTOS_MODELS_DIR.")

    resolved = pathlib.Path(raw_str).expanduser().resolve()
    if resolved == resolved.parent:
        raise PermissionError("Filesystem or drive root cannot be used as KRYPTOS_MODELS_DIR.")
    if {p.lower() for p in resolved.parts} & _SENSITIVE_DIR_PARTS:
        raise PermissionError("Sensitive directory cannot be used as KRYPTOS_MODELS_DIR.")

    for env_key in ("APPDATA", "LOCALAPPDATA", "WINDIR", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        val = os.environ.get(env_key, "").strip()
        if val:
            denied_root = pathlib.Path(val)
            # The temporary folder is allowed, although it is inside %LOCALAPPDATA%.
            temp_val = (os.environ.get("TEMP") or os.environ.get("TMP") or "").strip()
            if env_key == "LOCALAPPDATA" and temp_val:
                temp_root = pathlib.Path(temp_val).resolve()
                if resolved != temp_root and _is_same_or_child(resolved, temp_root):
                    continue
            if _is_same_or_child(resolved, denied_root):
                raise PermissionError(
                    f"KRYPTOS_MODELS_DIR '{resolved}' must not reside inside %{env_key}%."
                )

    if _is_same_or_child(resolved, PROJECT_ROOT / "workspaces"):
        raise PermissionError("KRYPTOS_MODELS_DIR must not reside inside repository workspaces/.")

    return resolved


def _detect_ram_gb() -> float:
    try:
        import psutil  # type: ignore[import-untyped]

        return round(psutil.virtual_memory().total / (1024**3), 2)
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            class _MemStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemStatusEx()
            stat.dwLength = ctypes.sizeof(_MemStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return round(stat.ullTotalPhys / (1024**3), 2)
        except Exception:
            pass

    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            return round((pages * page_size) / (1024**3), 2)
        except Exception:
            pass
    return 16.0


def detect_hardware_specs() -> dict[str, Any]:
    """Detect local GPU VRAM, system RAM, CPU cores, and free disk space."""
    from ..engine_runner import detect_hardware_profile

    try:
        hw = detect_hardware_profile()
    except (OSError, ValueError):
        hw = {}
    has_gpu = bool(hw.get("gpu_available"))
    return {
        "gpu_name": str(hw.get("gpu_name") or "GPU") if has_gpu else "CPU / Integrated Graphics",
        "vram_gb": float(hw.get("vram_total_gb") or 0.0) if has_gpu else 0.0,
        "vram_known": bool(hw.get("vram_known", True)),
        "unified_memory": has_gpu and bool(hw.get("unified_memory")),
        "ram_gb": _detect_ram_gb(),
        "cpu_threads": os.cpu_count() or 4,
        "free_disk_gb": get_disk_telemetry()["freeGb"],
    }


def _external_models_dir(chosen: str | pathlib.Path | None) -> tuple[str, str | None]:
    """The folder for the models, and why it is a bad choice when it comes from the settings and is one."""
    from .model_manager import resolve_models_dir

    if chosen is not None:
        return str(validate_models_dir_path(chosen)), None
    configured, source = resolve_models_dir()
    if source != "repo_default_models":
        try:
            return str(validate_models_dir_path(configured)), None
        except (OSError, ValueError) as exc:
            return str(configured), str(exc)
    if sys.platform == "win32":
        return f"{os.environ.get('SystemDrive', 'C:')}\\KryptosCore-Models", None
    return str(pathlib.Path.home() / "KryptosCore-Models"), None


# A shared memory is slower than that of a card and also holds the other programs.
_UNIFIED_WEIGHTS_SHARE = 0.45
# Beyond these sizes a processor alone answers too slowly to be useful.
_CPU_FAST_MAX_PARAMS_B = 4.0
_CPU_BALANCED_MAX_PARAMS_B = 8.0
_MIN_CTX = 4096
_LONG_CTX = 32768


class _Choice(NamedTuple):
    entry: dict[str, Any] | None
    num_ctx: int


def _choose_model(memory: memory_fit.Memory, kv_quant: str, *, max_params_b: float, ctx_cap: int, min_ctx: int) -> _Choice:
    """The largest catalogue model that Ollama can download and that fits with at least `min_ctx`."""
    from .model_manager import load_model_catalog

    on_card = memory.video_gb > 0
    room = memory.video_gb if on_card else memory.system_gb
    best = _Choice(None, min_ctx)
    for entry in load_model_catalog():
        params_b = float(entry.get("params_b") or 0.0)
        weights = float(entry.get("disk_required_gb") or 0.0)
        if entry.get("backend") != "ollama" or entry.get("role") in ("embeddings", "heavy_moe"):
            continue
        if params_b > max_params_b or (memory.unified and weights > memory.video_gb * _UNIFIED_WEIGHTS_SHARE / 0.70):
            continue
        geometry = memory_fit.geometry_from_weights(weights)
        ctx = memory_fit.largest_ctx(room - memory.margin_gb - weights, geometry, kv_quant, cap=ctx_cap)
        if ctx >= min_ctx and params_b > float((best.entry or {}).get("params_b") or 0.0):
            best = _Choice(entry, ctx)
    return best


class _Advice(NamedTuple):
    fast: _Choice
    balanced: _Choice
    alternatives: list[dict[str, Any]]
    memory: memory_fit.Memory
    kv_quant: str
    note: str | None


def _advise(vram: float, ram: float, *, unified: bool, vram_known: bool) -> _Advice:
    memory = memory_fit.describe_memory(vram, ram, unified=unified, vram_known=vram_known)
    kv_quant = "q8_0" if memory.video_gb > 0 else "f16"
    note = None if vram_known else "The video memory of this card is not known: the advice counts only the RAM."
    alternatives: list[dict[str, Any]] = []
    if memory.video_gb > 0:
        cap = 16384 if unified else _LONG_CTX
        fast = balanced = _choose_model(memory, kv_quant, max_params_b=math.inf, ctx_cap=cap, min_ctx=_MIN_CTX)
        if fast.entry and fast.num_ctx < cap:
            longer = _choose_model(memory, kv_quant, max_params_b=math.inf, ctx_cap=cap, min_ctx=cap)
            if longer.entry:
                alternatives.append({"model": longer.entry["ollama_tag"], "num_ctx": longer.num_ctx})
        if fast.entry is None:
            # The card is too small to hold a model alone: advise as if there were none.
            advice = _advise(0.0, ram, unified=False, vram_known=vram_known)
            return advice._replace(note=advice.note or "The card is too small for a whole model: it runs from the RAM.")
    else:
        cap = 8192 if ram >= 14.0 else _MIN_CTX
        fast = _choose_model(memory, kv_quant, max_params_b=_CPU_FAST_MAX_PARAMS_B, ctx_cap=cap, min_ctx=_MIN_CTX)
        balanced = _choose_model(memory, kv_quant, max_params_b=_CPU_BALANCED_MAX_PARAMS_B, ctx_cap=cap, min_ctx=_MIN_CTX)
        if fast.entry and balanced.num_ctx < fast.num_ctx:
            balanced = fast
    if fast.entry is None:
        note = "No model in the catalogue fits in the memory of this computer."
    return _Advice(fast, balanced, alternatives, memory, kv_quant, note)


def _tag(choice: _Choice) -> str | None:
    return str(choice.entry["ollama_tag"]) if choice.entry else None


def _heavy_moe_fits(vram: float, ram: float, *, unified: bool, free_disk_gb: float) -> bool:
    # On a shared memory the parts "on the card" and "in RAM" would be the same bytes counted twice.
    return not unified and vram >= 14.0 and ram >= 28.0 and free_disk_gb >= 60.0


def recommend_hardware_profile(
    vram_gb: float,
    ram_gb: float,
    *,
    gpu_name: str = "",
    free_disk_gb: float = 200.0,
    models_dir: str | pathlib.Path | None = None,
    unified_memory: bool = False,
    vram_known: bool = True,
) -> dict[str, Any]:
    """
    Compute portable tier, `num_ctx`, Heavy MoE anti-swap RAM guard, and
    safe `KRYPTOS_MODELS_DIR` configuration across multiple hardware classes.

    Only catalogue models that can really be downloaded are recommended; `None` means none suits.
    """
    resolved_models_dir, models_dir_warning = _external_models_dir(models_dir)
    vram = max(0.0, float(vram_gb))
    ram = max(1.0, float(ram_gb))
    advice = _advise(vram, ram, unified=unified_memory, vram_known=vram_known)
    heavy_enabled = _heavy_moe_fits(vram, ram, unified=unified_memory, free_disk_gb=free_disk_gb)
    tier_mode = "dual_tier" if heavy_enabled else "fast_only" if advice.memory.video_gb > 0 else "cpu_only"

    heavy_ctx, heavy_ram_gb, heavy_min_free_gb, wsl_memory_gb = 4096, 4, 8, 2
    if unified_memory:
        profile_id, label = "unified_memory", "Shared Memory (Apple Silicon / APU)"
    elif vram >= 22.0:
        profile_id, label = "enthusiast_24gb_vram", "Enthusiast Workstation (24+ GB VRAM)"
        heavy_ctx = 32768
        heavy_ram_gb = max(8, min(20, int(ram * 0.4)))
        heavy_min_free_gb = max(10, int(ram * 0.4))
        wsl_memory_gb = min(6, max(2, int(ram // 8)))
    elif vram >= 14.0:
        profile_id, label = "workstation_16gb_vram", "Desktop Workstation (16 GB VRAM)"
        heavy_ctx = 16384
        heavy_ram_gb = max(8, min(14, int(ram * 0.375)))
        heavy_min_free_gb = max(10, int(ram * 0.4375))
        wsl_memory_gb = min(4, max(2, int(ram // 8)))
    elif vram >= 6.0:
        profile_id, label = "laptop_8gb_vram", "Compact GPU Laptop (8 GB VRAM)"
        heavy_ctx = 8192
        heavy_min_free_gb = max(6, int(ram * 0.5))
    elif advice.memory.video_gb > 0:
        profile_id, label = "entry_gpu", "Entry GPU (less than 6 GB VRAM)"
    elif ram >= 14.0:
        profile_id, label = "cpu_only_16gb", "CPU-Only Laptop (16+ GB RAM)"
    else:
        profile_id, label = "cpu_compact", "Compact Low-Memory Host (<14 GB RAM)"
        heavy_ram_gb, heavy_min_free_gb = 2, 4

    env_overrides = {
        "KRYPTOS_MODELS_DIR": resolved_models_dir,
        "LOCAL_NUM_CTX": str(advice.fast.num_ctx),
        "HEAVY_MOE_CTX": str(heavy_ctx),
        "HEAVY_MOE_RAM_GB": str(heavy_ram_gb),
        "HEAVY_MOE_MIN_FREE_RAM_GB": str(heavy_min_free_gb),
        "OLLAMA_FLASH_ATTENTION": "1" if advice.kv_quant == "q8_0" else "0",
        "OLLAMA_KV_CACHE_TYPE": advice.kv_quant,
    }
    fast, balanced = _tag(advice.fast), _tag(advice.balanced)
    if fast and balanced:
        env_overrides |= {"LOCAL_FAST_MODEL": fast, "LOCAL_BALANCED_MODEL": balanced}

    return {
        "profile_id": profile_id,
        "label": label,
        "gpu_name": gpu_name or ("Dedicated GPU" if vram >= 6.0 else "CPU-Only"),
        "vram_gb": round(vram, 2),
        "vram_known": vram_known,
        "unified_memory": unified_memory,
        "ram_gb": round(ram, 2),
        "free_disk_gb": round(float(free_disk_gb), 2),
        "recommended_tier": tier_mode,
        "num_ctx": advice.fast.num_ctx,
        "heavy_moe_enabled": heavy_enabled,
        "heavy_moe_ctx": heavy_ctx,
        "heavy_moe_ram_gb": heavy_ram_gb,
        "heavy_moe_min_free_ram_gb": heavy_min_free_gb,
        "wsl_memory_gb": wsl_memory_gb,
        "local_llm_models_dir": resolved_models_dir,
        "models_dir_warning": models_dir_warning,
        "recommended_models": {
            "fast": fast,
            "balanced": balanced,
            "heavy": _heavy_moe_id() if heavy_enabled else None,
        },
        "alternatives": advice.alternatives,
        "note": advice.note,
        "env_overrides": env_overrides,
    }


def _heavy_moe_id() -> str | None:
    from .model_manager import load_model_catalog

    return next((str(entry["id"]) for entry in load_model_catalog() if entry.get("role") == "heavy_moe"), None)


def compute_hardware_tier_plan(
    vram_gb: float,
    ram_gb: float,
    *,
    cpu_threads: int = 4,
    unified_memory: bool = False,
    gpu_backend: str = "cpu",
    gpu_name: str = "",
    free_disk_gb: float = 200.0,
) -> dict[str, Any]:
    """
    Compute deterministic 5-Tier hardware simulation sizing (`tier_a`..`tier_e`),
    including `num_ctx`, `n_gpu_layers`, `threads`, `hardware_fit`, and `oom_safe`.
    """
    from .model_manager import evaluate_model_fit

    vram = max(0.0, float(vram_gb))
    ram = max(1.0, float(ram_gb))
    cores = max(1, int(cpu_threads))
    backend_norm = (gpu_backend or "cpu").strip().lower()
    advice = _advise(vram, ram, unified=unified_memory, vram_known=True)
    heavy_moe_enabled = _heavy_moe_fits(vram, ram, unified=unified_memory, free_disk_gb=free_disk_gb)
    on_card = advice.memory.video_gb > 0

    if unified_memory:
        tier_id, tier_label = "tier_e", "Tier E — Unified Memory (Apple Silicon / Linux APU)"
        resolved_backend = "metal" if backend_norm == "metal" else "unified"
        threads = max(2, cores - 2 if cores > 4 else cores)
    elif not on_card:
        tier_id, tier_label = "tier_a", "Tier A — CPU-Only Host"
        resolved_backend = "cpu"
        threads = max(1, cores - 1 if cores > 2 else cores)
    else:
        resolved_backend = backend_norm if backend_norm in ("cuda", "rocm") else "cuda"
        if vram >= 22.0 and ram >= 48.0:
            tier_id, tier_label = "tier_d", "Tier D — Workstation GPU (24+ GB VRAM / 64+ GB RAM)"
            threads = max(4, min(16, cores // 2))
        elif vram >= 14.0:
            tier_id, tier_label = "tier_c", "Tier C — Enthusiast GPU (16 GB VRAM / 32 GB RAM)"
            threads = max(4, min(12, cores // 2))
        else:
            tier_id, tier_label = "tier_b", "Tier B — Entry GPU (4-12 GB VRAM / 16 GB RAM)"
            threads = max(2, min(8, cores // 2))

    memory = advice.memory
    budget_gb = memory.video_gb if on_card else memory.system_gb
    entry = advice.fast.entry or {}
    hardware_fit = evaluate_model_fit(
        entry.get("disk_required_gb"),
        hardware={
            "vram_total_gb": vram if on_card else 0.0,
            "ram_total_gb": ram,
            "unified_memory": unified_memory,
        },
        ctx=advice.fast.num_ctx,
        kv_quant=advice.kv_quant,
    )

    return {
        "tier_id": tier_id,
        "tier_label": tier_label,
        "gpu_name": gpu_name or resolved_backend.upper(),
        "gpu_backend": resolved_backend,
        "vram_gb": round(vram, 2),
        "ram_gb": round(ram, 2),
        "unified_memory": unified_memory,
        "memory_budget_gb": round(budget_gb, 2),
        "safe_ceiling_gb": round(budget_gb, 2),
        "recommended_model": _tag(advice.fast),
        "model_size_gb": entry.get("disk_required_gb"),
        "quant": "Q4_K_M",
        "recommended_max_params_b": entry.get("params_b") or 0,
        "num_ctx": advice.fast.num_ctx,
        "n_gpu_layers": -1 if on_card else 0,
        "threads": threads,
        "heavy_moe_enabled": heavy_moe_enabled,
        "hybrid_moe_offload": heavy_moe_enabled,
        "note": advice.note,
        "hardware_fit": hardware_fit,
        "oom_safe": hardware_fit["outcome"] == ("fits" if on_card else "partly"),
    }
