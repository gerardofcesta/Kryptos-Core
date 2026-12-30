# Architecture

The gateway is a FastAPI application on `127.0.0.1` (a free port, or `8787` when connected programs need a fixed address). The desktop window uses `pywebview`, the interface React and TypeScript, with every file served locally.

![Kryptos Core architecture](assets/architecture.svg)

---

## 1. Parts and boundaries

```mermaid
flowchart TB
    subgraph SURFACES["Client Surfaces (Strict Loopback Only)"]
        DESK["Native Desktop Window — pywebview private_mode / Linux --app"]
        CLI["Headless SSH CLI — kryptos-core serve | chat | models | doctor"]
        IDE["External IDE & MCP Clients — optional fixed port (:8787)"]
    end

    subgraph BOUNDARY["Kryptos Core ASGI Process (127.0.0.1)"]
        MW["GatewaySecurityMiddleware — Host · Anti-CSRF · Token · Strict CSP"]
        PFW["Deterministic Prompt Firewall — PEM / API Keys / IBAN / PII Redaction"]
        COORD["Dual-Tier Engine Coordinator — VRAM Mutual Exclusion & Token Ledger"]
        GRAG["Ghost & Vault RAG Engine — Mutable bytearray 0x00 Wipe & BM25"]
        MM["Model Manager — Memory Fit · Range Resume · Zero-Copy"]
        TOOLS["Shared Table · Code Audit (read-only) · Queued Jobs · MCP Tools"]
    end

    subgraph ENGINES["External Local Inference Backends (User-Installed, Gitignored)"]
        FAST["Fast / Balanced Tier — Ollama (:11434) / llama.cpp / LM Studio"]
        HEAVY["Heavy MoE Tier — Colibri (:11435) Hybrid VRAM + RAM + NVMe Offload"]
    end

    DESK -->|"Ephemeral Loopback + RAM Token"| MW
    CLI -->|"runtime.json (0600) Auto-Discovery"| MW
    IDE -->|"Bearer / X-Kryptos-Token"| MW
    MW --> PFW
    PFW --> COORD
    PFW --> GRAG
    MW --> MM
    MW --> TOOLS
    COORD -->|"Loopback HTTP"| FAST
    COORD -->|"Loopback HTTP"| HEAVY
```

---

## 2. The parts in detail

### 2.1 Cross-Platform Instance Lock & OS Path Resolution (`instance_lock.py`, `paths.py`)
* **Single-Instance Guarantee:** Uses Win32 named kernel mutex (`Local\KryptosCore_SingleInstance_v1`) on Windows—matching Inno Setup `AppMutex`—and non-blocking `fcntl.flock(LOCK_EX | LOCK_NB)` on a `0600` lockfile (`kryptoscore.lock`) on Linux and macOS, with zero unguarded `ctypes.WinDLL` imports on POSIX.
* **Canonical Storage Layout (`app_paths.v1`):**
  * **Windows:** `%LOCALAPPDATA%\KryptosCore\data` (`ephemeral_cache=True` disables persistent web cache).
  * **Linux (XDG):** `~/.local/share/kryptoscore` (via `XDG_DATA_HOME`) and `XDG_RUNTIME_DIR` (`0700`).
  * **macOS:** `~/Library/Application Support/KryptosCore`.
  * **Portable Override:** Placing `portable.flag` beside the binary redirects state into `./data` across all three operating systems.

### 2.2 Dual-Binding Discovery (`runtime_state.py`)
* By default (`developer_gateway_enabled = False`), Kryptos Core binds `127.0.0.1:0`. Once the kernel assigns a free ephemeral port, `write_runtime_file()` atomically writes `<data_dir>/runtime.json` (`schema: "kryptos.runtime.v1"`) with owner-only ACLs (`0600`).
* Local consumers (`kryptos-core chat`, diagnostic scripts) invoke `read_active_runtime()`, which verifies both schema integrity and live process existence via `psutil.pid_exists(pid)` before connecting. On graceful exit (`atexit` / signal handler), `runtime.json` is unlinked.

### 2.3 Engine Coordinator & Safe Tuning (`engine/coordinator.py`, `services/tuning_bounds.py`)
* **One engine command at a time (`engine/tier_switcher.py`):** a lock shared by every copy of the program on this computer; starting the heavy engine stops the fast one.
* **VRAM Mutual Exclusion:** Prevents simultaneous residency of competing large backends unless explicitly supported by free VRAM headroom.
* **Virtual Model Routing:** `auto`, `local-fast` and `local-balanced` use the models set in `LOCAL_FAST_MODEL` and `LOCAL_BALANCED_MODEL`. While neither is set, they use the first installed model that can answer. `auto` tries a larger model when the answer does not respect the requested JSON schema. `local-heavy` is the optional heavy engine.
* **Deterministic Layer-1 Tuning Bounds:** Computes OS VRAM reserves and per-token KV-cache cost (`q8_0` vs `f16`) in `< 1 ms` to enforce `[min, recommended, max_safe]` context length and GPU layer bounds across Tiers A–E.

### 2.4 Ghost & Vault RAG (`rag/store.py`)
* **Ghost Mode (`GhostRagStore`):** Stores ingested chunks inside mutable `bytearray` buffers in process RAM. Clearing a session or shutting down overwrites every buffer byte with `0x00` before dereferencing, minimizing residual memory exposure.
* **Documents are quoted, not obeyed (`rag/context.py`):** passages reach the model in a `user` message, between delimiters drawn for each request that a document cannot imitate, with the instruction to treat them as reference material. This lowers the risk of orders hidden in a document; no wording removes it.
* **Word search (`rag/search.py`, `rag/stemming.py`):** BM25 and TF-IDF cosine over word roots. Every word is indexed by both its Italian and its English root, so no language has to be guessed; scripts written without spaces are searched by pairs of characters.
* **Search by meaning (`rag/semantic.py`):** vectors from a local embedding model, prepared in the background in batches of 16, kept in RAM and erased with their passage. The two rankings are merged with reciprocal rank fusion; any failure falls back to words and is declared in `search_mode` and `semantic`.
* **Safe Document Parsers (`rag/documents.py`, `rag/reader_process.py`):** PDF and Word files are opened in a separate process with a time and memory limit. Supports `.txt`, `.md`, `.csv`, `.json`, `.py`, `.ts` (stdlib), `.docx` (stdlib `zipfile` + `defusedxml` blocking XXE/entity expansion), and `.pdf` (via optional `pymupdf` with exact `1`-based page mapping).

### 2.5 Tools & Security Boundaries
* **No commands:** no route or tool runs a command proposed by a model or changes the user's files.
* **Browser access (`browser_access.py`, `routes/auth.py`):** the interface exchanges a single-use code from the startup link for the gateway key, which it keeps in memory only.
* **Code audit (`services/code_audit.py`, `path_policy.py`):** read-only secret scan, over HTTP and MCP; it has no screen in the interface. Links and junctions are not followed, and every file is checked again after it is opened, so a path replaced during the scan cannot lead outside the chosen folder. Skipped items are counted with the reason and rule out a pass.
* **Shared table (`services/shared_table.py`, `routes/table.py`):** assistants of different companies exchange messages through the MCP tools `table_read` and `table_post`, each with its own key; the owner opens, approves, pauses and closes it from the interface. Kryptos Core starts none of those programs. `table_read` waits up to 45 seconds, below the limit after which some clients give up. Memory only, always masked, one table at a time.
* **Questions on documents (`ask_documents` in `routes/mcp.py`):** the local model reads the passages and the caller receives its answer with the sources. The passages are masked before the local model reads them.
* **Queued jobs (`services/batch_runner.py`):** Checkpointed asynchronous batch processor with GPU thermal and system RAM watchdogs that pause execution before hardware throttling occurs.
