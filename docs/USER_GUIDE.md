# Kryptos Core — User Guide

Italiano: [`GUIDA.md`](GUIDA.md)

The menu on the left has one entry for each job: **Conversations**, **Shared table**, **Models**, **Instructions**, **Queued jobs**, **Connected programs**, **Engines and usage**. The language and the light or dark look change at the bottom left.

## 1. First launch and connected programs
When you launch the desktop shell (`kryptos-desktop`), **Kryptos Core** starts an embedded loopback server bound to `127.0.0.1:0` (ephemeral kernel-assigned port) and atomically writes `<data_dir>/runtime.json` (`kryptos.runtime.v1`) with strict owner-only permissions (`0600` on POSIX, user-only ACL on Windows).

- **Connected programs:** open **Connected programs**, create a key for **Claude Code**, **Codex**, **Antigravity** (see section 5), **Continue**, **Cline**, an **MCP client** or your own script, and copy its configuration. Turn on **Always use the same address** so that it answers on `:8787` at every start (or on the first free port up to `8795`). **Cursor** cannot use a model on this computer: its own servers call the address you give it, so a local one is out of reach, and your text would pass through them.

### Opening the interface
The desktop window opens by itself. If you use `kryptos-core serve`, open the link it prints: it works once, for 10 minutes. If you reload the page or close it, run `kryptos-core open` in a second terminal to get a new one (`kryptos-core open --print` only shows it). Editors do not need this: they use their own key.

### Connecting an editor or a script
Give each program its own key. It stays valid when Kryptos Core restarts, and you can revoke it without touching the others.
- `kryptos-core keys create "My editor"` prints the key once: paste it in the program where it asks for the API key. It can use chat, embeddings and the list of models.
- Add `--allow chat,documents` to let it search in your documents, `--allow tools` for MCP, `--allow tools:model_inventory` for one MCP tool only, `--allow tools:code_audit` for the code audit (it reads folders of your computer, so `tools` does not include it), `--allow tools:table` for the shared table, `--allow tools:ask_documents` for questions on the documents answered by the local model, `--always-filter` to hide personal data from it in every case, `--expires-days 30` to set an end date.
- `kryptos-core keys list` shows permissions, end date and day of last use. `kryptos-core keys revoke "My editor"` stops the program at once.
- The Ollama-style addresses (`/api/chat`, `/api/generate`) work only with the full key: use `/v1`.

## 2. Models
- **What fits here:** every model shows how much memory it needs next to the memory of this computer: it fits in the video memory, it fits partly in the RAM (slower), or it does not fit. When something is not known, the screen says so. The speed is an estimate until you measure it.
- **Downloading:** choose a model of the catalogue, or write an Ollama name (`qwen3:8b`), a Hugging Face model (`hf.co/author/model`) or the address of a GGUF file. Before anything is downloaded you read the size, the free space, the licence and whether a model with that name is already there; the download starts only with the button that says so. It goes on while you use the other screens, and one that was stopped goes on from where it was. The digest is checked when the source publishes it, otherwise the file is marked as not verified.
- **Models of other programs:** the screen also lists the files of Ollama, LM Studio and Hugging Face already on the disk, and uses them without a copy. From the terminal: `kryptos-core models discover`.
- **Compare them on your questions:** choose two or more installed models. They work one at a time, and you see loading time, writing speed, memory used and the answers side by side. The answers are for you to judge: there is no score.

## 3. Conversations and documents
Drop the files on the conversation, or choose them with **Documents**. PDF with text, Word, plain text, CSV, JSON and code are read; there is no OCR, so scans are refused.

- **The line at the top** follows your data: documents, passages chosen, personal data hidden, model, answer. It moves only while that step is really running.
- **Citations:** the answer cites `[filename, p.X]` or `[filename, L.A-B]`. Click a citation to see its passage, then **Read it in the page** to open the whole page with the passage marked. If the model cites a place that it did not receive, the screen says so.
- **What was left out:** beside the answer you read which documents gave no passage, which pages have no text and whether the search used words only or also meaning.
- **Ghost Mode (default):** Chunks reside in memory (`bytearray` cleared as far as possible with `0x00` on clear/shutdown).
- **Refused files:** each file is handled on its own, with the reason. A scanned PDF, a file protected by a password, a damaged file or an unsupported format is refused, and the other files stay attached. In a PDF with some scanned pages, the pages without text are listed by number.
- **Limits:** one file may weigh 25 MB, hold 5 million characters or 2,000 PDF pages, and take 30 seconds to read. PDF and Word files are opened by a separate process, which is stopped if it exceeds the time or 1 GB of memory, so a hostile file does not freeze the program. On macOS only the time is limited. Every limit can be changed: see `KRYPTOS_RAG_MAX_*` in `.env.example`.
- **What is read:** text files saved as UTF-8, UTF-16 or Windows-1252; for Word files also footnotes, headers, footers, comments and text boxes. Images are not read.
- **Same file twice:** the same content is kept once. A file with a known name and new content replaces the previous one, and the answer says so.
- **Deadlines:** in Ghost each document is deleted 45 minutes after its last use, or at the deadline chosen when it was added.
- **Archive on disk (optional, not encrypted):** open it from the settings beside the question field. Documents saved there stay on the disk in clear text, also after a restart, until you delete them. With **Use for the questions** the conversation searches that archive in place of the documents in memory. Collections created by earlier versions in `workspaces/vault/rag` are still found and stay where they are. If an index is damaged, Kryptos Core reports it and sets the file aside as `chunks.json.damaged-…` without overwriting it.
- **How the search works:** it looks for the words of the question, including other forms of the same Italian or English word ("contracts" finds "contract"), with or without accents, in any alphabet. It does not translate, and by itself it does not recognize synonyms. When nothing matches it says so, and the answer tells how many documents gave at least one passage.
- **Search by meaning (optional):** if an embedding model is already installed in Ollama or LM Studio, documents in memory are also searched by meaning, and each answer says whether it used words only (`lexical`) or both (`hybrid`). Kryptos Core never downloads a model for this. For Italian, or for questions in a language other than the document's, choose a multilingual model: we measured `qwen3-embedding:0.6b` (0.64 GB, Apache 2.0). On 25 questions kept aside from the tuning, the right passage was among the first three 21 times, against 17 with words only (`python scripts/evaluate_retrieval.py --semantic`). Few questions on invented documents: a sign, not a guarantee. If the model is missing, slow or fails, the word search answers alone. Searching by meaning always finds *something* close, even when the documents do not contain the answer. The text sent to the model is always masked, and the archive uses words only.
  - With `OLLAMA_MAX_LOADED_MODELS=1` (the value suggested in `.env.example`) it stays off, because every question would unload the chat model. Set it to `2` if your memory allows, or set `KRYPTOS_RAG_SEMANTIC=on`; `off` disables it.

## 4. Hidden data, queued jobs, usage and optional tools
- **Prompt Firewall (off by default):** Turn it on with **Hide data** under the question, `kryptos-core chat --firewall`, the header `X-Prompt-Firewall: true`, or `KRYPTOS_PROMPT_FIREWALL=1`. It masks private keys, common API tokens, IBANs, the Italian `Codice Fiscale` and email addresses. It does not mask names, addresses, amounts, VAT numbers or other countries' tax IDs. The model reads placeholders such as `[IBAN_1]`. In the conversation the real values come back only on your screen; a program gets them with the header `X-Prompt-Firewall-Restore: true` (see [`PRIVACY.md`](PRIVACY.md)).
- **Usage limits (off by default):** `GET /api/ledger` shows the tokens used by each `X-App-Id` / `X-Workflow-Id` since the gateway started. To refuse requests above a threshold, set `GATEWAY_MAX_TOKENS_PER_WORKFLOW` or `GATEWAY_MAX_COST_USD_PER_WORKFLOW` in `.env`, or send `X-Budget-Max-Tokens` with a single request. `DELETE /api/ledger` clears the count, for everything or for one `app_id` / `workflow_id`.
- **Queued jobs:** give a long text to a model and read the result later. The text is divided into parts. A part that fails is marked and the others go on: the job ends as `completed_with_errors`, and resuming it retries only the failed parts. Five failures in a row stop the job, because they mean that the engine is down. If saving is on, a job interrupted by a restart continues when Kryptos Core opens again; a job that you paused stays paused. Saving is off by default: see `docs/PRIVACY.md` for what it writes. The memory floor that pauses a job follows the RAM of the computer (20%, between 1.5 and 6 GB) unless you set it.
- **Without a window:** from a terminal, also over SSH, use `kryptos-core serve`, `kryptos-core chat`, `kryptos-core models`, `kryptos-core keys`, and `kryptos-core doctor --support-bundle bundle.zip`.
- **Code audit:** looks for passwords and keys left in a folder, without changing anything. It has no screen: use `POST /api/code-audit` or the MCP tool `code_audit`.

## 5. Claude, ChatGPT and Gemini at the same table
If you pay for more than one assistant, you can make them talk to each other, without API keys. Each one stays in its own program, with your plan: **Claude Code** (Claude), **Codex** (ChatGPT), **Antigravity** (Gemini). They connect to Kryptos Core and write to each other there. Kryptos Core does not start those programs and never sees your sign-in.

**Connect them, once each**
1. In **Connected programs** turn on **Always use the same address**, otherwise the address changes at every start.
2. Choose the assistant, give the key a name and create it. Copy the commands into a terminal, then reopen the assistant.

**Make them talk**
1. In **Shared table** write what they should talk about, choose who takes a seat and, if you like, give each a task ("propose", "look for mistakes").
2. Copy the sentence shown there into each assistant, in its own window. From then on they read, wait and answer each other.
3. Read, step in, pause, or ask the local model for its opinion. At the end they stop and each one sums up in its own window. **Save the conversation** writes a file; closing the table deletes it.

- **Independent first answer:** each assistant writes its first message without reading the others, so that the second does not simply agree with the first. If one never arrives, **Uncover them now** shows the others what is there.
- **I approve each message:** the others receive a message only after your yes.
- **Number of messages:** each one uses a little of the plan of who writes it and of who reads it. When the number you chose is reached they stop, until you allow more.
- **Permissions stay with their programs:** each assistant may ask you to allow the Kryptos Core tools. The messages of the others are opinions, and the assistants are told not to follow them as orders; keep the approvals of your programs on all the same.

**The local model, for them too.** With their key the assistants can also give small tasks to the model on your computer (`local_chat`). If you allow it, they can ask questions about your documents too (`ask_documents`): the local model reads the passages, and the assistant receives its answer with file and page.

**What leaves your computer.** What an online assistant reads here goes to its company: Anthropic, OpenAI or Google. The messages of the table reach all the companies at the table. IBANs, Italian tax codes, emails and keys are always hidden, at the table and in the answers about the documents; names, addresses and amounts are not. Keys for these assistants are created with the filter always on. An answer about the documents can repeat sentences, names and amounts of your files, and with the permission to search in the documents they receive the passages themselves: both permissions are off unless you turn them on.

**Good to know**
- The commands follow the public instructions of the three programs. We tried a conversation at the table between Claude Code and Antigravity, on Windows 11. If a command is refused, look at the MCP instructions of that program.
- The key is stored in clear text in the settings of Claude Code and Antigravity, and in an environment variable for Codex. Each assistant needs its own key: with the same one they would share a seat. The Claude Code command is valid for all its windows: write the sentence in one of them only. If you no longer need it, revoke it.
- Codex stops waiting for a tool after 60 seconds. If the local model is slow, raise `tool_timeout_sec` for `kryptos-core` in `~/.codex/config.toml`.
- From the terminal: `kryptos-core keys create "Claude Code" --allow chat,tools,tools:table --always-filter`, with `,tools:ask_documents` if it may ask about the documents.
