# Changelog

What changes for the people who use Kryptos Core. If you have a clone or a fork of an earlier version, clone the repository again.

## [3.3.0] — 2026-12-30

### Security
- **Code audit:** on Windows a folder junction, and on Linux and macOS a linked file, could make it read outside the chosen folder. It no longer follows links, even when they appear during the scan.
- **Request limits:** a request without a valid key is refused before its body is read. The others stop at 20 MB (documents: 100 MB) and at 100 levels of nested JSON.
- **Terminal commands:** `chat` and `open` send the key and the text only to the gateway started by you. When it is not running they say so and send nothing.
- **Key files on Windows:** a permission given directly on the file, not through its folder, was left in place, so another account could keep reading the key. The whole access list is now replaced with your account only.
- **Support bundle:** it no longer contains the path of the models folder. `serve` no longer prints every request.
- **Prompt Firewall:** it masked only the messages, so tool definitions, schemas and field names went to the model as they were. It now covers the whole request. When it is on for everything, only `0`, `false`, `no` or `off` in the header turns it off.
- **Prompt Firewall, what it recognizes:** IBANs split by line breaks or dots, emails with accents, and more kinds of keys. Images are no longer altered, ordinary text in capitals is no longer taken for an IBAN, and long unusual texts no longer block the program. An IBAN with missing or extra characters is no longer masked.
- **Hostile files:** PDF and Word files are read by a separate process with a time limit and, on Windows and Linux, a memory limit (tested on Windows only so far). A 28 KB PDF could block the program for a minute. Size, pages, text, passages and archive expansion have limits that can be changed (`KRYPTOS_RAG_MAX_*`).
- **Orders hidden in documents:** the text of a document reaches the model as quoted user material and no longer as a system message.
- **Prompt Firewall:** a key or an IBAN is no longer cut between two passages, which let part of it through. Results of `/api/rag/query` and of the MCP tool `rag_query` are masked when the filter is on. So are the names of the documents that gave no passage, and what a connected program reads in the documents of the conversations.

### Added
- **Shared table:** Claude Code, Codex (ChatGPT) and Antigravity (Gemini) talk to each other through Kryptos Core, each in its own program and with the plan you already have, without API keys. You choose the topic and the tasks, read everything, approve the messages if you want, and set how many there can be. The local model can give its opinion. Tried with Claude Code and Antigravity at the same table, on Windows 11.
- **Ready setups for Claude Code, Codex and Antigravity** in *Connected programs*.
- **`ask_documents` (MCP):** an assistant asks about your documents, the local model reads them, and its answer comes back with file and page, always masked. It needs its own permission.
- **Keys that always filter:** `kryptos-core keys create NAME --always-filter`, or the box in *Connected programs*. The program cannot turn the filter off.
- **`GET` and `DELETE /mcp`** answer 405, as the protocol asks of a server without streams or sessions.
- **Your data back in the answer:** the model reads `[IBAN_1]` in place of an IBAN. With the header `X-Prompt-Firewall-Restore: true` the answer has the real value again, also while it is streamed and in tool arguments. Keys and tokens never come back. Limits in `docs/PRIVACY.md`.
- **MCP 2026-07-28:** clients of this version connect without a session. Those that open with `initialize` work as before, now up to version `2025-11-25`.
- **`DELETE /api/ledger`:** clears the count of the tokens used, for everything or for one program.
- **A key for each connected program:** `kryptos-core keys create | list | revoke`, with limited permissions, optional end date and immediate revocation. Editors stay connected when Kryptos Core restarts. Programs that read `gateway.token` work as before, but a separate key is safer.
- **Model comparison (`POST /api/benchmark/compare`):** measures the installed models one at a time (loading, first token, reading and writing speed, memory) and runs short quality tests that a program can check, in Italian and English. Own questions stay in memory. See `docs/BENCHMARKS.md`.
- Queued jobs can be deleted, with their saved files.
- A comparison and an overnight job no longer use the engine together: the second one is refused with the reason (409).
- **Search by meaning:** if an embedding model is already installed in Ollama or LM Studio, documents in memory are searched by words and by meaning. Nothing is downloaded, and each answer says which search was used (`search_mode`). It stays off when `OLLAMA_MAX_LOADED_MODELS=1`; see the user guide. Measured with `qwen3-embedding:0.6b`: right passage among the first three in 21 questions out of 25, against 17 with words only.
- **Better word search:** other forms of Italian and English words, missing accents, numbers written with different separators and non-Latin alphabets are found.
- **Coverage:** each search says how many documents gave a passage and which did not, and tells apart no documents, expired documents and no match.
- **Page text:** `GET /api/rag/documents/{doc_id}/pages/{page}`.
- **`scripts/evaluate_retrieval.py`:** a repeatable measure of the document search on invented documents.

### Changed
- **Usage limits:** there is none unless you set one. Before, after 500,000 tokens every request was refused until a restart. `X-Budget-Max-Tokens` now applies only to its own request.
- **MCP tools:** `local_chat` and `rag_query` accept any text, addresses and file names included. Wrong arguments and refused folders now come back as a tool result with `isError`, which the model can read, and no longer as HTTP 403.
- **OpenAI errors:** a request with missing fields gets 400 and `{"error": …}` instead of 422. A streamed answer that cannot start has its real HTTP status.
- **Code audit:** it now has its own address, `POST /api/code-audit`; the old one, `/api/orchestrator/code-audit`, still works. It reads every text file instead of a few extensions, recognizes more passwords and provider keys, and lists what it could not read. `.git`, `node_modules` and images are never read, and the answer says so; any other file that could not be read makes the result `incomplete`.
- **Model downloads:** `POST /api/models/pull` no longer exists. The only way is prepare, then start with consent. A model that is already there is replaced only with a second confirmation (`confirm_overwrite`, or `--replace` on the command line). Sizes and licences that nobody published are shown as unknown.
- **Memory estimate:** wizard, traffic light and tuning limits use one calculation (weights, KV cache, margin). The wizard recommends only models that can be downloaded, or says that none fits.
- **Short names without settings:** `auto`, `local-fast` and `local-balanced` use the first installed model that can answer, until you choose one in `.env`. Before, they asked for a model that a new computer does not have.
- **Ready instructions:** rewritten, each in English and in Italian; the interface shows those of its language. The names of the files changed: `programming`, `technical-analysis`, `creative-writing`, `direct-answers` and their Italian versions. Instructions you saved do not change.
- **Messages of the program:** errors of the API and of the terminal are all in English; the interface has both languages.
- **`KRYPTOS_MODELS_DIR`** is the name of the setting for the models folder; `LOCAL_LLM_MODELS_DIR` still works.
- **Queued jobs:** saved jobs start again after a restart; a failed part is marked and the others go on.
- **Benchmark:** the writing speed is measured from the first token and no longer includes loading.
- **Conversations:** with the filter on, the real values come back in the answer on your screen; the model still reads only the placeholders.
- **Conversations and documents:** a citation opens the whole page with the passage marked. The screen names the pages without text, says why a file was refused and which documents gave no passage. The archive on disk has its own panel and can answer questions.
- **New look:** white and graphite surfaces, lighter titles, fewer dividing lines, and one strong color, ochre, for the passage found and for what needs you.
- **Program icon:** the same sign as the interface, in place of the old green one.
- **Example model files:** they start from the standard Qwen 3 14B and Qwen 3.8 27B (Apache 2.0). Before, they started from community versions of these models without saying so. The one unfiltered model of the catalogue is marked as such and is never suggested. Models you already have do not change.
- **Allowed folders:** the limit for the code audit and the Vault is now `KRYPTOS_ALLOWED_ROOTS`; `ORCHESTRATOR_ALLOWED_ROOTS` still works.
- **Models and queued jobs screens:** rebuilt. Every model shows how much memory it needs next to the memory of this computer, its licence before the download, and a comparison of the installed models. The short benchmark left the interface; `POST /api/benchmark/run` still works.
- **Small computers:** the recommended model is now Qwen 3 4B Instruct (Apache 2.0). The licence of Qwen 2.5 3B, recommended before, allows only research and non-commercial use. If you downloaded it, it still works; check its licence.
- **Vault:** new collections are saved in the Kryptos Core data folder. Those in `workspaces/vault/rag` are still found where they are. A damaged index is set aside and reported, never overwritten. The Vault is not encrypted, and the program now says so.
- **References:** text files are cited by line, also in `/api/rag/query`.
- **MCP `rag_query`:** without `collection` it searches every document in memory, chat included.
- **Narrow windows:** the language button is always there, and the memory of each model is readable without scrolling sideways.

### Removed
- **Go Mode and the Orchestrator:** the two features that could change files and run commands, off since 3.2.1, with their options, routes, screens and Docker sandbox. Kryptos Core works on documents and connects programs to local models; running commands belongs to a separate tool. The routes no longer exist (404; 403 with the key of a connected program). `/v1/health` no longer has `orchestrator_active`, the telemetry no longer has `orchestrator`. Reports saved by the Orchestrator in `workspaces/vault/` stay where they are.
- **Old fallback page:** the plain HTML interface used when the main one was missing. The main one is always included.
- **Cursor example:** Cursor calls the address from its own servers, so it cannot reach a model on this computer. The configuration for Continue now uses its current format, `config.yaml`.
- **Code audit, package names:** the check marked common packages such as `django` as suspicious and is gone. Without a network, a list of the packages that exist is not available. The `slopsquatting` field remains, with `checked: false`.
- **Code audit, gitleaks:** no longer run when installed, because it reads the folder on its own, outside the new limits.
- **Open WebUI (`services/docker-compose.yml`):** it ran without a password and outside the protections of Kryptos Core. If you used it, its data stays in its Docker volume until you delete it.
- **`OLLAMA_ORIGINS` in `.env.example`:** it let any page on this computer use Ollama directly. If your `.env` has it, delete that line.

### Fixed
- **Context chosen in Engines and usage:** Ollama ignored it unless Kryptos Core had started it, so long documents could be cut without a word, or a model could load with more context than the card holds. Requests now go through Ollama's own chat interface, which honours it.
- **Reasoning of a model:** it stays out of the answer also when the model does not open it, and with the field that Ollama uses. It is no longer sent to the assistants that ask `local_chat`.
- **Tokens:** the count of an answer appears with Ollama too.
- **Variety (temperature):** the starting value is 0.2 instead of 0.7, better for answers on documents.
- **PDF files too heavy to read** are reported as such on Linux and macOS too, no longer as damaged.
- **Closing the program** no longer waits for requests that stay open: after 2 seconds they are ended.
- **Tables written by a model** are shown as tables, no longer as lines with bars.
- **Connected programs:** the ready setup of a program no longer shows the key created for another.
- **Choice of the model:** models that only search documents no longer appear among those that answer.
- **Due diligence example:** with `--live-llm` it could send the key and the text through a system proxy. It now talks to the local gateway directly.
- **Queued jobs:** a job whose parts are all done is marked as finished at once, even when memory is short or the card is hot.
- An incomplete or longer download never becomes the final file; two downloads of the same model no longer mix.
- Ollama names that point to other servers are refused.
- Pinned SHA-256 digests are no longer lost when the manifest cannot be read.
- Models in Ollama's newer catalogue and in moved folders are found.
- On computers with more than one graphics card, the one with the most memory is used.
- Saving a preset no longer loses the fields that were not sent.
- `KRYPTOS_PROMPT_FIREWALL=1` now also covers the benchmark and the tuning advisor.
- **Refused files:** each file is handled on its own, with a reason and a stable code. Before, one bad file stopped the others or caused an internal error.
- **Reading:** Word notes, headers, comments and text boxes, and text files saved as UTF-16 or Windows-1252, are read correctly. Pages without text in a PDF are listed.
- **Duplicates and versions:** the same content is kept once; a file with a known name replaces the previous version.
- **Deadlines:** each document has its own and is deleted at that time, not at the next request.
- **Packaged program:** it now starts from `scripts/packaged_app.py`; `desktop.py` could not run outside its package.

## [3.2.1] — released with 3.3.0

Security corrections, recommended for everyone who uses 3.2.0 or an earlier version.

### Security
- **Access key:** another program on the same computer could obtain the key of the running gateway, and with it read the loaded documents. The key is now given only in exchange for a single-use code, contained in the link that Kryptos Core opens or prints at startup.
- **Go Mode and Orchestrator:** a program holding the key could propose a command and approve it by itself. Both features are now off, and only a startup option can turn them on: `--enable-go-mode`, `--enable-orchestrator`.
- **Key file:** its permissions are now restricted before the key is written, not after.
- `SECURITY.md` now lists the limits that remain.

### Changed
- **Opening the interface:** use the link printed by `kryptos-core serve`; the plain address shows a page that asks for a link. Reloading the page also requires a new one: `kryptos-core open`. The desktop window and the Windows launcher do this by themselves.
- **For integrations:** `GET /api/auth/session-token` no longer exists. Programs that read `gateway.token`, such as IDEs, work as before.

## [3.2.0] — 2026-12-28

### Security
- **Ollama cloud models:** they answer on the local address but run on Ollama's servers. The gateway now refuses them before sending any text and leaves them out of the model lists.
- **Prompt Firewall:** the filter, when on, now also covers `/api/chat`, `/api/ollama/chat`, `/api/generate`, `/v1/embeddings` and, through the environment variable, batch jobs. Before, these routes sent the text unfiltered. IBANs in lowercase or with hyphens are now masked. The Orchestrator is still not covered.
- **Go Mode:** the Level 5 shield also protects `.env` files, `gateway.token`, `runtime.json` and key files; `install_package` runs only a single package-manager command.
- **Model downloads:** a file without a published SHA-256 digest is no longer reported as verified.
- **Privacy audit (`scripts/privacy_audit.py`):** the check now looks for home paths, text hidden as character codes and dependencies outside the repository, and can read a word list of your own, kept outside the repository.

### Fixed
- **`kryptos-core chat` and `--live-llm`:** they no longer replace the token of the running gateway, which made every request fail with `401`.
- **Missing model:** the error now says which setting to change, instead of only naming a model that is not installed.
- **Windows:** the launcher, the tray icon and other scripts now also start with the PowerShell included in Windows, not only with PowerShell 7. The launcher now opens a visible app window: it started the app without a console, where the server stopped at once, and asked Windows to hide its window. The tray icon no longer prevents the window from opening.
- **Linux installer:** the installed commands now find the web interface, model catalog and prompts.
- **Batch jobs and MCP `local_chat`:** both failed on every call to the model.
- **Documents:** scanned PDFs, PowerPoint, Excel and old Word files are refused with a reason, instead of being indexed as empty or unreadable text.
- **Due diligence demo (`examples/financial-due-diligence/`):** the 3.1.0 demo printed preset text and fallback values, and some page citations were wrong. Values are now read by rules from the redacted text and cited to the page where they were found, with `NOT FOUND` when absent. Companies and documents are synthetic; no AI model is called unless `--live-llm` is passed, and it now accepts loopback addresses only.

### Added
- **Prompt Firewall checkbox** in the chat settings, off by default.

### Changed
- **Names:** two presets are now `direct-answers` and `creative-writing`; the default model names are now `local-general:latest` and `heavy-moe`. To keep your own names, set `LOCAL_BALANCED_MODEL` and `HEAVY_MOE_MODEL_ID`.
- **Release files:** builds are started by hand after testing. No ready-made program is attached to this version; install from source.
- **Interface and README:** claims that were not measured, and comparisons with other products, were removed.
- **Quickstart (`README.md`):** prerequisites, commands tested from a fresh clone, and what the Prompt Firewall does and does not cover.
- **Wording (`README.md`, `pyproject.toml`):** "air-gapped" replaced with "loopback-only", because models can be downloaded from the network with explicit consent. The README now states that the prompt firewall is opt-in.

## [3.1.0] — 2026-11-27

### Added
- **Due diligence example (`examples/financial-due-diligence/`):** reads two invented company filings, hides IBANs, tax codes and emails, and prints a memo with the page of each value.
- `KRYPTOS_PROMPT_FIREWALL=1` as another name for `LOCAL_LLM_PROMPT_FIREWALL=1`.

### Changed
- **Limits written down:** the documentation says what can remain in memory, in the swap file and on the graphics card after a document is deleted, and how reliable the memory estimate is for Mixture-of-Experts models.

## [3.0.0] — 2026-11-27

- First public release: local gateway with an access key, documents in memory, model downloads with confirmation, memory estimate and Prompt Firewall.
