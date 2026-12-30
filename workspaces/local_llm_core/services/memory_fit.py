"""The one memory estimate behind the wizard, the traffic light and the tuning limits.

    needed = weights + KV cache + margin
    KV cache = 2 (keys and values) * layers * KV heads * head size * bytes per value * context

The margin covers the working buffers of the engine and what the screen and the system keep for
themselves. The result has three outcomes: the model fits in video memory, it fits partly in the memory
of the computer (slower), or it does not fit. When a figure is not known the outcome says so.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal, NamedTuple

Outcome = Literal["fits", "partly", "does_not_fit", "unknown"]

ENGINE_BUFFERS_GB = 0.8
UNIFIED_SHARE = 0.70  # what a computer with shared memory lets its graphics chip use
UNIFIED_HARD_SHARE = 0.85
WEIGHTS_GB_PER_B_PARAMS = 0.65  # 4-bit files
CTX_STEPS: tuple[int, ...] = (2048, 4096, 8192, 16384, 24576, 32768, 49152, 65536, 131072)
KV_BYTES: dict[str, float] = {"q4_0": 0.5, "q8_0": 1.0, "f16": 2.0, "fp16": 2.0}


class Geometry(NamedTuple):
    """Shape of the KV cache. `kv_heads` is a mean when the layers differ."""

    layers: int
    kv_heads: float
    head_dim: int
    known: bool = False

    def kv_gb_per_1k(self, kv_quant: str = "q8_0") -> float:
        per_token = 2.0 * self.layers * self.kv_heads * self.head_dim * KV_BYTES[kv_quant]
        return per_token * 1024.0 / 1024**3


def geometry_from_params(params_b: float) -> Geometry:
    """Estimate from the size alone; it leans towards the models of that size with the larger cache."""
    for limit, shape in ((2.0, (16, 8, 64)), (4.5, (28, 8, 128)), (9.5, (32, 8, 128)), (16.0, (48, 8, 128))):
        if params_b <= limit:
            return Geometry(*shape)
    return Geometry(64, 8, 128) if params_b <= 40.0 else Geometry(80, 8, 128)


def geometry_from_weights(weights_gb: float) -> Geometry:
    return geometry_from_params(weights_gb / WEIGHTS_GB_PER_B_PARAMS)


def geometry_from_gguf(info: Mapping[str, Any]) -> Geometry | None:
    """Read the real shape from the metadata Ollama returns for an installed model."""
    arch = info.get("general.architecture")
    try:
        layers = int(info[f"{arch}.block_count"])
        heads = info[f"{arch}.attention.head_count"]
        kv_heads = info.get(f"{arch}.attention.head_count_kv") or heads
        if isinstance(kv_heads, list):
            kv_heads = sum(kv_heads) / len(kv_heads)
        head_dim = int(info.get(f"{arch}.attention.key_length") or info[f"{arch}.embedding_length"] // heads)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    return Geometry(layers, float(kv_heads), head_dim, known=True) if min(layers, kv_heads, head_dim) > 0 else None


def video_margin_gb(vram_total_gb: float) -> float:
    """Kept free on a dedicated card: engine buffers and screen, 10% and never less than 1.5 GB."""
    return round(max(1.5, 0.10 * vram_total_gb), 2)


def ram_margin_gb(ram_total_gb: float) -> float:
    """Kept free for the system: a quarter on small computers, 6 GB from 24 GB up, 15% on large ones."""
    return round(max(2.0, min(6.0, 0.25 * ram_total_gb), 0.15 * ram_total_gb), 2)


class Memory(NamedTuple):
    """What a computer can give to a model."""

    video_gb: float  # total of the card, or the share of a shared memory
    margin_gb: float
    system_gb: float  # RAM a model can spill into
    unified: bool = False
    known: bool = True


def describe_memory(
    vram_gb: float,
    ram_total_gb: float,
    *,
    ram_free_gb: float | None = None,
    unified: bool = False,
    vram_known: bool = True,
) -> Memory:
    if unified:
        shared = max(vram_gb, ram_total_gb)
        spill = (UNIFIED_HARD_SHARE - UNIFIED_SHARE) * shared
        return Memory(round(UNIFIED_SHARE * shared, 2), ENGINE_BUFFERS_GB, spill, True, shared > 0)
    spill = max(0.0, ram_total_gb - ram_margin_gb(ram_total_gb))
    if ram_free_gb is not None:
        spill = min(spill, max(0.0, ram_free_gb))
    margin = video_margin_gb(vram_gb) if vram_gb > 0 else ENGINE_BUFFERS_GB
    return Memory(vram_gb, margin, spill, False, vram_known and (vram_gb > 0 or ram_total_gb > 0))


def needed_gb(weights_gb: float, geometry: Geometry, ctx: int, kv_quant: str, margin_gb: float) -> float:
    return weights_gb + geometry.kv_gb_per_1k(kv_quant) * ctx / 1024.0 + margin_gb


def judge(needed: float, memory: Memory) -> Outcome:
    if not memory.known or not math.isfinite(needed):
        return "unknown"
    if memory.video_gb > 0 and needed <= memory.video_gb:
        return "fits"
    return "partly" if needed <= memory.video_gb + memory.system_gb else "does_not_fit"


def largest_ctx(available_gb: float, geometry: Geometry, kv_quant: str, *, cap: int = CTX_STEPS[-1]) -> int:
    """Largest context step whose cache stays within `available_gb`; 0 when not even the first does."""
    per_1k = geometry.kv_gb_per_1k(kv_quant)
    return max((step for step in CTX_STEPS if step <= cap and per_1k * step / 1024.0 <= available_gb), default=0)
