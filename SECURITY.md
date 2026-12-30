# Security

How Kryptos Core protects your data, what it does not protect against, and how to report a problem. What the project's own tests cover is in [`docs/SECURITY_TESTS.md`](docs/SECURITY_TESTS.md).

## Protections

1. **No telemetry, and this computer only:**
   - All gateway and UI HTTP traffic binds exclusively to loopback (`127.0.0.1` / `localhost` / `[::1]`). Non-loopback bind attempts (`0.0.0.0`) are rejected by `kryptos-core serve` and desktop configuration validators.
   - `GatewaySecurityMiddleware` enforces loopback `Host` header allowlists (anti-DNS rebinding -> `403`), `Origin`/`Sec-Fetch-Site` validation (anti-CSRF -> `403`), constant-time `X-Kryptos-Token` / `Authorization: Bearer` authentication (`401`), `Content-Type: application/json` (`415`), `Cache-Control: no-store`, and strict CSP (`script-src 'self'`, zero `'unsafe-inline'`).
   - **Request limits.** Without a valid key a request is refused before its body is read. With one, bodies stop at 20 MB (documents: files up to 100 MB, sent as base64) and JSON at 100 nested levels, whatever `Content-Length` declares.
   - **The commands check who is listening.** `kryptos-core chat` and `kryptos-core open` send the key and the text only if the process recorded in your private `runtime.json` is the one listening on that port. When no gateway is running they send nothing and say so.
   - **The access key is never handed out on request.** The interface obtains it with a single-use code contained in the link that Kryptos Core opens or prints when it starts (valid for 60 seconds when opened by the program, for 10 minutes when printed). Request headers are not accepted as proof of being the interface, because any local program can write them. `kryptos-core open` creates a new link and works only for the user who can read `gateway.token`.
   - **Separate keys for connected programs.** `kryptos-core keys create NAME` gives a program its own key instead of the full one. The full key is new at every start; these stay valid until revoked or expired.
     - *Permissions:* `chat` (chat, embeddings, list of models; the default), `documents` (search in the loaded documents), `tools` (MCP; `tools:NAME` for a single tool). Three permissions are never included in `tools`: `tools:code_audit` (it reads folders of the computer), `tools:ask_documents` (the local model reads the documents, in memory and in the archive, and its answer is returned; it can contain sentences of the documents) and `tools:table` (the shared table). Through MCP, `rag_query` also needs `documents` and `local_chat` also needs `chat`. The list of MCP tools shows to each program only those its key can use.
     - *Always refused:* managing keys, models, engines and settings, uploading or deleting documents, batch jobs, and every route not listed in `access_policy.py`.
     - *Storage:* `<data_dir>/access_keys.db` holds only the SHA-256 of each key, which is shown once. If the file is damaged, no such key works.
     - *Revocation* takes effect at once and stops answers in progress within about half a second.
     - *Usage* is recorded under the name of the key: the program cannot choose another name, start a new count to escape a limit you set, switch engine, or turn off a Prompt Firewall that you turned on, for everybody or for that key (`--always-filter`).
     - *Shared table:* the seat is the name of the key, so an assistant cannot write in the name of another. Only the full key opens, reads as owner, approves or closes the table.
2. **Private files and one instance at a time:**
   - `<data_dir>/gateway.token` and `<data_dir>/runtime.json` (`kryptos.runtime.v1`) are written with owner-only ACLs, set before the key is stored, (`0600` on POSIX; on Windows the whole access list is replaced with your account only).
   - Process-wide single-instance locking (`instance_lock.py`) uses `fcntl.flock` on POSIX and `CreateMutexW` (`Local\KryptosCore_SingleInstance_v1`) on Win32. The Windows tray icon has its own lock (`Local\KryptosCore_Tray_v1`).
3. **Model downloads and releases:**
   - Model downloads require explicit 2-step user authorization (`prepare -> start`), restrict origins to allowlisted HTTPS model registries, validate redirects hop-by-hop (`follow_redirects=False`), reject raw IPv4/IPv6/IPv6-mapped IPv4/decimal/octal/hex hosts and userinfo spoofing, and compare the SHA-256 digest before promoting `.part` files when the registry publishes one (otherwise the file is reported as `UNVERIFIED_NO_MANIFEST`). Ollama models are accepted only from Ollama's own registry and `hf.co`, never from another server written in the name.
   - Release pipelines emit deterministic `SHA256SUMS.txt` checksums and `CycloneDX 1.5` SBOMs (`sbom.cyclonedx.json`).
4. **Prompt Firewall, and no way to run commands:**
   - `prompt_firewall.py` is off by default (`X-Prompt-Firewall: true` or `KRYPTOS_PROMPT_FIREWALL=1` turns it on). It redacts PEM private keys, common API tokens, IBANs, the Italian `Codice Fiscale` and email addresses on `/v1/chat/completions`, `/v1/embeddings`, `/mcp` tool arguments and the Ollama-style routes, plus batch jobs, the benchmark, the model comparison and the tuning advisor when enabled through the environment.
   - Requests to a chat model get numbered placeholders (`[IBAN_1]`). With `X-Prompt-Firewall-Restore: true` the gateway puts the values back in the answer; the list of values stays in memory for that request only. Private keys and API tokens are never kept or put back.
   - It does **not** redact names, addresses, amounts, VAT numbers or other countries' tax IDs. It is a risk reduction, not anonymization.
   - **Kryptos Core does not run commands proposed by a model, nor change your files on its behalf.** The read-only code audit stays available.
5. **What memory can still hold (documents in Ghost mode):**
   - Ghost RAG enforces **zero intentional disk persistence** (no SQLite/vector-file writes) and performs best-effort `0x00` overwrites on mutable `bytearray` chunk stores upon TTL expiry or `/api/rag/clear`.
   - **Out-of-Scope Memory Artifacts:** Standard user-space CPython allocates transient immutable `str`/`bytes` buffers during document parsing (`pymupdf` / `defusedxml`, in a separate process that ends after 10 idle seconds) and JSON serialization that remain on the heap until overwritten by the allocator; OS virtual-memory paging may swap unlocked pages unless disk/swap encryption is enabled (`EncryptPagingFile=1` / LUKS / FileVault); and inference backends (`Ollama` / `llama.cpp`) retain prompt context in GPU VRAM KV-caches until evicted or process exit. For strict NDA workflows, operate on full-disk-encrypted workstations with encrypted swap.

## Known Limits

- **The full key opens everything.** Any program that receives the key in `gateway.token` can read the documents loaded in Ghost RAG and use every feature that is on. Give each program its own key instead.
- **What separate keys do not stop.** They limit a program that uses only the key you gave it. A program running as your own user can still read your files, `gateway.token` included, or add a key for itself.
- **No request limit for each key.** A program with `chat` can keep the engine busy; revoke its key to stop it.
- **Code audit.** It stays available with the full key. A separate key can use it only through `/mcp` and only with its own permission, `tools:code_audit`. It never changes files, but it can be pointed at any folder that is not a system folder, and returns file names, line numbers and the kind of secret found, never the secret itself. It does not follow links out of the folder. It recognizes common formats only: no findings does not mean no secrets.
- **Assistants that talk to each other.** A message of one assistant can contain orders for another, written by it or copied from a page it read. They are told that messages are opinions and never orders, but no wording removes the risk: keep the approvals of your programs on, and use *I approve each message* when they work on something important.
- **Programs running as your own user** can read `gateway.token`, as they can read your other files. Kryptos Core does not protect against malware already running in your account.
- **Linux, shared computers:** when the program opens the browser by itself, other users can briefly see the link in the process list. The code works once and expires after 60 seconds; if someone else used it first, your page asks for a new link: in that case, restart Kryptos Core. To avoid this, copy the link printed by `kryptos-core serve`.

## Reporting a Vulnerability

Before reporting a security issue:
1. Create a diagnostic archive with `kryptos-core doctor --support-bundle bundle.zip` (it removes user and computer names, personal folders, emails, IBANs and keys; look inside before you send it).
2. Report privately through **GitHub Security Advisories** on this repository and do not open a public issue.
3. Never attach `.env`, `gateway.token`, `runtime.json`, or raw model weights.
