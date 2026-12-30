# Kryptos Core

[![CI](https://github.com/gerardofcesta/Kryptos-Core/actions/workflows/ci.yml/badge.svg)](https://github.com/gerardofcesta/Kryptos-Core/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-475569)](LICENSE)

Ask questions about your own documents with an AI model that runs on your computer. Every citation in the answer opens the page it points to, and nothing is uploaded.

Kryptos Core is free and open source, for Windows, Linux and macOS. It works in front of the model server you already use: [Ollama](https://ollama.com), [LM Studio](https://lmstudio.ai) or [llama.cpp](https://github.com/ggml-org/llama.cpp). The interface is in English and Italian.

![An answer with its citation linked to the passage on page 3 of the document](docs/assets/answer-with-page.png)

*Invented contract, real answer from Qwen 3 4B. "Data hidden" is on: the model read `[IBAN_1]`, and the account number came back only on the screen.*

## What it does

- **Conversations on documents.** PDF with text, Word, plain text, CSV, JSON and code. The files stay in memory and are deleted 45 minutes after their last use, unless you save them in the archive on disk, which is not encrypted.
- **Citations you can check.** One click shows the passage, another opens the whole page with the passage marked. The screen also says which documents gave nothing.
- **A filter for personal data,** off by default. It hides IBANs, the Italian tax code (*codice fiscale*), email addresses, private keys and common API keys before the text reaches the model. [It does not hide names, addresses or amounts](#what-the-filter-hides).
- **Models that fit your computer.** For each model you see the memory it needs, the licence and the size before you download it, and you can compare the installed ones on your own questions.
- **One address for your programs.** Editors, scripts and MCP clients connect through an OpenAI-compatible API (`/v1`) and MCP (`/mcp`), each with its own key and permissions, which you can revoke.
- **A shared table for assistants.** Claude Code, Codex (ChatGPT) and Antigravity (Gemini) can write to each other through Kryptos Core, each with the plan you already have and without API keys. You read everything and can approve each message. What an online assistant reads there goes to its company.
- **Queued jobs and code audit.** Long texts are worked through part by part and can continue after a restart. The audit looks for passwords and keys left in a folder and changes nothing.

Kryptos Core does not run commands proposed by a model and does not change your files on its behalf.

## Start

You need [git](https://git-scm.com), [uv](https://docs.astral.sh/uv/) and a model server. With Ollama, for example:

```bash
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

This model takes 2.5 GB. Then:

```bash
git clone https://github.com/gerardofcesta/Kryptos-Core.git
cd Kryptos-Core
uv run --extra ocr kryptos-core serve
```

The first run downloads the Python packages. Leave the terminal open and open the link it prints: it works once, so that no other program on the computer can use it. If you reload the page, run `uv run --extra ocr kryptos-core open` in a second terminal.

There is no ready-made installer: the program runs from this folder.

**From the terminal:**

```bash
uv run --extra ocr kryptos-core chat "Explain what a covenant is in two sentences"
```

Without `--model`, it uses the first installed model that can answer. To choose one for good, copy `.env.example` to `.env` and set `LOCAL_FAST_MODEL`. Add `--firewall` to turn the filter on.

**In its own window:** `uv run --extra ocr kryptos-desktop`. On Linux, `./scripts/install.sh` adds the commands and a menu entry ([Linux guide](docs/LINUX_GUIDE.md)).

**Without any model:** this example reads two invented company filings with fixed rules and prints a memo with the page of each value. You can also [read the memo](examples/financial-due-diligence/sample_output_audit_memo.md) without installing anything.

```bash
uv run --extra ocr python examples/financial-due-diligence/run_nda_due_diligence.py
```

## Connect a program

```bash
uv run --extra ocr kryptos-core serve --port 8787
uv run --extra ocr kryptos-core keys create "My script"
```

The second command prints the key once. The default permission covers chat, embeddings and the list of models; `--allow` adds documents, MCP tools or the shared table.

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="THE_KEY")
answer = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Hello"}],
)
```

**Connected programs**, in the interface, creates the key and gives a ready configuration for Claude Code, Codex, Antigravity, Continue, Cline and other MCP clients.

## How it is protected

![The path of a request: entry, permissions, personal data, model, answer](docs/assets/security-layers.svg)

- **This computer only.** The gateway listens on `127.0.0.1`, checks the `Host` and `Origin` of every request and asks for a key. Pages of other sites cannot use it.
- **No telemetry.** The only connections to the internet are the model downloads you ask for. Ollama's cloud models are refused before any text is sent.
- **Checked downloads.** Size, licence and free space are shown first. The SHA-256 digest is compared when the source publishes it; otherwise the file is reported as not verified.
- **Hostile files.** PDF and Word files are read by a separate process with a time limit and, on Windows and Linux, a memory limit.

A program that runs with your own account can read your files, the key of Kryptos Core included. The other limits are in [SECURITY.md](SECURITY.md), and what is kept in memory or on disk is in [docs/PRIVACY.md](docs/PRIVACY.md).

### What the filter hides

The filter uses fixed rules. Turn it on with **Hide data** under the question, with `--firewall`, with the header `X-Prompt-Firewall: true`, or for everything with `KRYPTOS_PROMPT_FIREWALL=1`.

| | |
| :--- | :--- |
| **Hidden** | IBANs with correct check digits, the standard Italian tax code, email addresses, private keys, common API tokens and the keys of connected programs |
| **Not hidden** | Names, addresses, phone numbers, amounts, VAT numbers, tax IDs of other countries, IBANs with missing characters, values split between two messages, anything inside images |

The model reads placeholders such as `[IBAN_1]`. Private keys and tokens never come back in the answer. The filter lowers the risk; it does not make a document anonymous, so read a text before you share it.

## What has been tested

- **By hand, on Windows 11:** every screen and the main functions with Qwen 3 4B, downloaded from the program itself; the shared table between Claude Code and Antigravity.
- **By hand, on Ubuntu 24.04 under WSL:** the example, the installer and the gateway, without a model.
- **By the automatic tests:** Windows, Linux and macOS. macOS has no other test.

Codex has a ready setup, taken from its public instructions, that has not been tried by hand. Reports are welcome.

```bash
uv run --extra dev --extra ocr pytest -q
uv run python scripts/privacy_audit.py --strict
```

## Documents

- [User guide](docs/USER_GUIDE.md) · [Guida in italiano](docs/GUIDA.md)
- [Privacy](docs/PRIVACY.md) · [Security and known limits](SECURITY.md) · [Security tests](docs/SECURITY_TESTS.md)
- [Architecture](docs/ARCHITECTURE.md) · [Memory and hardware](docs/HARDWARE_COMPATIBILITY_MATRIX.md) · [Measurements](docs/BENCHMARKS.md) · [Linux](docs/LINUX_GUIDE.md)
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## Credits

Kryptos Core contains no engine and no model. The work of running models is done by [Ollama](https://github.com/ollama/ollama), [llama.cpp](https://github.com/ggml-org/llama.cpp), LM Studio and, for very large models, Colibri. Licences are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Kryptos Core is released under the [MIT licence](LICENSE).
