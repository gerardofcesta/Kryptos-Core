# Memory and hardware

Which model size suits which computer, and how the estimate is made. The rules are in [`hardware_wizard.py`](../workspaces/local_llm_core/services/hardware_wizard.py) and are checked by [`test_hardware_tiers.py`](../workspaces/tests/test_hardware_tiers.py).

## Five kinds of computer

| Tier | Hardware Class | RAM / VRAM | Backend | Default Model Target | `num_ctx` | `n_gpu_layers` | CPU Threads | Heavy MoE / Hybrid Offload |
| :---: | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: |
| **Tier A** | Low CPU-Only | `8 GB` RAM · `0 GB` VRAM | CPU | `4B Q4_K_M` | `4096` | `0` | `cores - 1` | Disabled |
| **Tier B** | Entry GPU | `16 GB` RAM · `8 GB` VRAM | CUDA / ROCm | `7B Q4_K_M` | `24576` | `-1` (Full) | `min(8, cores // 2)` | Disabled |
| **Tier C** | Enthusiast GPU | `32 GB` RAM · `16 GB` VRAM | CUDA / ROCm | `14B Q4_K_M` | `32768` | `-1` (Full) | `min(12, cores // 2)` | Heavy MoE with `28+ GB` RAM and `60+ GB` free disk |
| **Tier D** | Workstation GPU | `64+ GB` RAM · `24+ GB` VRAM | CUDA / ROCm | `32B Q4_K_M`, or `14B` for long documents | `8192` on `24 GB`, `32768` with the `14B` | `-1` (Full) | `min(16, cores // 2)` | Full + Heavy MoE |
| **Tier E** | Unified Memory (Apple Silicon / Linux APU) | `16 GB` or `32 GB` Unified | Metal / Unified | `7B Q4_K_M` (`16 GB`) · `14B Q4_K_M` (`32 GB`) | `16384` | `-1` | `cores - 2` | Disabled: the memory is one, it is not counted twice. `70%` cap |

---

## Memory-Fit Classification (`evaluate_model_fit`)

Formula, in [`memory_fit.py`](../workspaces/local_llm_core/services/memory_fit.py), shared by the wizard, the traffic light and the tuning limits:

- `required_gb = weights + kv_cache(ctx, quant) + margin`
- `kv_cache = 2 × layers × KV heads × head size × bytes per value × ctx`. For an installed Ollama model the shape is read from the model; otherwise it is estimated from its size, leaning towards the larger cache.
- `margin = max(1.5 GB, 10%)` on a card, `0.8 GB` on a shared memory or without a card.
- RAM kept for the system: a quarter below 24 GB (at least 2), 6 GB from there up, 15% from 40 GB up.

The wizard recommends the largest model of the catalogue that Ollama can download and that fits with at least 4,096 tokens, and the largest context that still fits. If nothing suits, it says so.

> **Scope & Architectural Confidence Note:** This sizing rule is a prudent estimate for standard dense and GQA `GGUF` transformers. For recent **sparse Mixture-of-Experts (MoE)** and **Multi-Head Latent Attention (MLA)** architectures (e.g., DeepSeek-V2/V3/R1 derivatives), treat `required_gb` as a **conservative heuristic with confidence margins**, since active expert routing buffers and compressed latent KV states deviate from uniform dense layer footprints.

| Traffic Light | Condition (Discrete GPU / CPU) | Condition (Unified Memory `Tier E`) | Expected Throughput & Behavior |
| :--- | :--- | :--- | :--- |
| **Green (`gpu_fluid`)** | `required_gb <= total_vram_gb` | `required_gb <= total_ram_gb * 0.70` | Full GPU / Unified residence (`~20–120 tok/s`). |
| **Yellow (`hybrid_offload`)** | `required_gb <= total_vram_gb +` RAM left after the part kept for the system | `required_gb <= total_ram_gb * 0.85` | Partial CPU/RAM offload (`~6–18 tok/s`). |
| **Red (`too_heavy`)** | Exceeds hybrid threshold | Exceeds `85%` unified RAM | Explicit warning prior to download/load to prevent swap/OOM. |
| **White (`unknown`)** | The memory of the card or the size of the model is not known | Same | No promise is made. |

## Cross-Platform Acceleration Notes

- **NVIDIA CUDA (Windows / Linux):** Detected via `nvidia-smi` with flash-attention and `q8_0` KV-cache enabled at `>= 6 GB` VRAM.
- **AMD ROCm (Linux):** Detected via `rocm-smi` / sysfs (`amdgpu`); GPU offload activates at `>= 6 GB` VRAM.
- **Apple Silicon Metal (macOS) & Unified APUs (Linux):** Strictly capped at **`70%`** of unified RAM so OS compositor buffers never starve or trigger swap thrashing.
- **CPU-Only Hosts:** Forces `n_gpu_layers=0`, conservative `num_ctx=4096` below `14 GB` of RAM, and zero GPU driver dependency.
