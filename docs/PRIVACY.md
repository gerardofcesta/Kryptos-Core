# Privacy

**Kryptos Core** is designed to run on your own computer, without telemetry.

---

## 1. Network: this computer only, no telemetry

- **Loopback-Only Enforcement:** Every managed service (`gateway`, `Ollama`, `Colibri`, `LM Studio`, `llama.cpp`) normalizes and binds strictly to `127.0.0.1` / `localhost` / `[::1]`.
- **Telemetry Disabled by Default:** `.env.example` and process runners enforce `DO_NOT_TRACK=1`, `HF_HUB_DISABLE_TELEMETRY=1`, `SCARF_NO_ANALYTICS=true`, `ANONYMIZED_TELEMETRY=false`, `OLLAMA_NOHISTORY=1`, `OLLAMA_NO_CLOUD=1`, and `KVSAVE=0`. These reach only the programs that Kryptos Core starts: an Ollama that was already running keeps its own settings.
- **Ollama Cloud Models Refused:** Ollama also offers models that answer on the local address but run on its servers. Before sending any text to Ollama, the gateway checks the model and refuses those (`403`); they are also left out of the model lists. To turn them off in Ollama as well, set `OLLAMA_NO_CLOUD=1` for Ollama itself and restart it.
- **Explicit-Consent Model Downloads:** Remote pulls via `/api/models/download/prepare` -> `/api/models/download/start` never run automatically, restrict connections to allowlisted HTTPS model hosts, and compare the SHA-256 digest when the registry publishes one.
- **Zero-CDN Frontend:** All stylesheets, icons, and React bundles are compiled locally inside `workspaces/offline-chat/web/dist/` with zero external URLs.

---

## 2. What stays in memory, what is written to disk

- **Ephemeral Desktop Window:** `desktop.py` enforces `pywebview` `private_mode=True` with `storage_path=None`, preventing browser disk caches, cookies, or `localStorage` persistence.
- **RAM-Only Chat & Session Token:** Conversation state and the active gateway session token reside strictly in process/browser RAM.
- **Ghost RAG Ephemeral RAM Indexing (Zero Intentional Disk Persistence):** Document chunks uploaded in Ghost mode are indexed exclusively in volatile RAM (never written to SQLite, vector DB files, or disk temp directories) and mutable `bytearray` chunk stores are overwritten with `0x00` when its deadline passes (45 minutes after its last use, checked by a timer even if nobody asks anything), on `/api/rag/clear`, or at shutdown as a best-effort memory hygiene measure.
- **Search by meaning:** if an embedding model is installed in your local Ollama or LM Studio, the text of every passage and question of Ghost documents is also sent to that model, on the same address used for the chat and always masked by the filter, even when the filter is off. Ollama cloud models are refused. `KRYPTOS_RAG_SEMANTIC=off` disables it.
- **Vault is not encrypted:** the optional Vault writes the full text of the documents, readable by any program running with your account, in `rag-vault` inside the Kryptos Core data folder (`LOCAL_LLM_RAG_VAULT_DIR` changes it; `/api/rag/status` returns the location and `"encrypted": false`). For confidential documents keep Ghost, or use an encrypted disk.
- **Transparent Memory Boundaries (Threat Model):** Because Kryptos Core runs in user-space CPython alongside external inference runtimes (`Ollama`, `llama.cpp`, `Colibri`), best-effort `bytearray` zeroization does **not** zeroize transient immutable Python `str`/`bytes` objects created while reading a document prior to garbage collection, the copy held by the separate process that reads PDF and Word files (it receives them through a pipe, never through the disk, and ends after 10 idle seconds, on clear or at shutdown), unencrypted OS swap/pagefile pages (note: `privacy_audit.py --strict` checks `EncryptPagingFile=1` on Windows), or active attention KV-caches held inside GPU VRAM during generation.
- **Queued jobs:** they stay in memory unless you turn on saving for a job. With saving on, the input text, the answers, the extra instructions and the progress are written unencrypted to `<data_dir>/batch/<job_id>.json`, so that the job continues after a restart. The answer to the request says so. The file stays until you delete the job (`DELETE /api/batch/jobs/<job_id>`).
- **Volatile KV-Cache Policy:** Heavy MoE sessions default to `KVSAVE=0` so intermediate attention states are never intentionally serialized to NVMe/SSD storage in Ghost mode.

---

## 3. Access to the gateway and to files

- **Anti-DNS-Rebinding & Anti-CSRF:** `GatewaySecurityMiddleware` validates `Host`, `Origin`, and `Sec-Fetch-Site` against loopback allowlists and requires an owner-only `gateway.token` (`0600` POSIX / user-only Windows ACL) via `X-Kryptos-Token` or `Authorization: Bearer`. The interface receives the key only in exchange for a single-use code contained in the link opened or printed at startup. Connected programs can have their own keys with limited permissions (`kryptos-core keys`); only their SHA-256 and the day of last use are stored.
- **Strict CSP & No-Store Caching:** UI responses enforce `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'` and `Cache-Control: no-store`.
- **MCP Tools:** `/mcp` requires the key. No tool opens an address found in its arguments: a text sent to `local_chat` or `rag_query` is only read as text, and an argument that the tool does not have is refused. `code_audit`, the only tool that reads a folder you name, refuses `.env`, `.ssh`, `.aws`, `.pem`, `gateway.token`, network shares and `..`.
- **Online assistants that you connect:** Claude Code, Codex and Antigravity run on your computer but answer from the servers of Anthropic, OpenAI and Google. What they read through `/mcp` goes there. Kryptos Core sends them nothing by itself: they receive only what they ask for, within the permissions of their key.
  - *Shared table:* every message, yours included, reaches the companies of the assistants at the table. IBANs, Italian tax codes, emails and keys are masked before anyone reads them; the rest is not. The conversation stays in memory until you close the table or the program.
  - *`ask_documents`:* the local model reads the passages, already masked, and its answer, the file names and the pages are returned. The answer can repeat what the documents say, names and amounts included, and whoever asks many questions can put a document together again: it needs its own permission, off by default.
  - *`rag_query`* returns the passages themselves and needs the permission `documents`.
  - *Keys that always filter:* whatever such a program sends or asks, the filter stays on, and paths no longer show your account name. The interface suggests it for these assistants; on the command line it is `--always-filter`.
- **No commands:** Kryptos Core does not run commands proposed by a model, nor change your files on its behalf.

---

## 4. Prompt Firewall: What It Hides and What It Does Not

The filter is off by default. Turn it on with the header `X-Prompt-Firewall: true`, or for every request with `KRYPTOS_PROMPT_FIREWALL=1`. It uses fixed rules, so it recognizes only what has a fixed form.

- **Recognized:** IBANs, the standard Italian `Codice Fiscale`, email addresses, PEM private keys and common API tokens, the keys of connected programs included.
- **Not recognized:** names, postal addresses, phone numbers, amounts, VAT numbers, tax IDs of other countries, a `Codice Fiscale` with letters in place of digits, an IBAN with missing characters, a value split between two messages (at the shared table too), and anything written inside an image or an encoded file.
- **What the model reads:** in requests to a chat model (`/v1/chat/completions`, `/api/chat`, `/api/generate` and the MCP tool `local_chat`), `[IBAN_1]`, `[CODICE_FISCALE_1]` or `[EMAIL_1]`. The same value gets the same number within a request. Keys and tokens become `[REDACTED:API_TOKEN]` or `[REDACTED:PRIVATE_KEY]`. Embeddings, document search and batch jobs use the form without numbers (`[REDACTED:IBAN]`).
- **Getting the values back:** with the header `X-Prompt-Firewall-Restore: true` the gateway replaces the placeholders in the answer with the values of that same request, also in streamed text and in tool arguments. Without it, the answer keeps the placeholders. Keys and tokens never come back.
- **Where the values are kept:** in the memory of the gateway, until that request ends. They are not written to disk or to the logs, and requests do not share them. A connected program can ask for them too: it gets back only what it sent itself in that request, never passages of your documents.
- **How many came back:** the response header `X-Prompt-Firewall-Restored`. A streamed answer sends its headers before the text, so the number arrives at the end: the comment `: prompt-firewall-restored=N` before `data: [DONE]`, or the field `prompt_firewall_restored` in the last line of the Ollama-style routes.
- **Placeholders written by others:** if your text already contains `[IBAN_1]`, that number is not used for a real value. A number invented by the model is left as it is.
- **Keep in mind:** an answer with the values put back contains personal data again. The program that receives it, or a tool called with those arguments, sees the real values. A model can also put a value in the wrong place, so check the answer before using it.

---

## 5. Check it yourself

```bash
uv run python scripts/privacy_audit.py --strict
```
