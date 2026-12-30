# Security tests

These tests are written and run by the project itself. They are not an external audit, and passing them does not prove that no weakness exists. They run on Windows, Linux and macOS at every change. The protections and their known limits are in [`SECURITY.md`](../SECURITY.md).

```bash
uv run --extra dev --extra ocr pytest -q
uv run python scripts/privacy_audit.py --strict
uv run python scripts/prepare_public_release.py --check
```

## What is tried

| What a hostile program, page or file tries | What must happen | Tests |
| :--- | :--- | :--- |
| A page of another site calls the gateway, or uses a false `Host` or `Origin` | Refused with 403 | `test_adversarial_security.py`, `test_server_security.py` |
| A request without a key, with a wrong key or with a wrong content type | Refused with 401 or 415, before the body is read | `test_adversarial_security.py`, `test_request_limits.py` |
| A local program pretends to be the interface to obtain the key | It gets nothing; the link works once and expires | `test_local_access.py` |
| A program goes beyond the permissions of its key, or uses a revoked key | Refused; answers in progress stop | `test_access_keys.py` |
| A download points or redirects to this computer, to a private network or to a cloud metadata service, also with disguised addresses | Refused at every step | `test_adversarial_security.py`, `test_model_downloads.py` |
| A model file has a wrong size or digest | It never becomes the final file | `test_model_integrity.py`, `test_model_downloads.py` |
| A PDF or Word file tries to block the program or fill the memory | The reading process is stopped, the program goes on | `test_rag_reader_process.py`, `test_rag_documents.py` |
| A document contains orders for the model | It reaches the model as quoted material, not as an instruction | `test_rag_context.py` |
| A folder link or junction leads the code audit outside the chosen folder | It is not followed, even if it appears during the scan | `test_code_audit.py` |
| Personal data in a request with the filter on | Replaced in messages, tools, schemas and names | `test_prompt_firewall.py`, `test_placeholders.py` |
| An Ollama model that runs on remote servers | Refused before any text is sent | `test_cloud_models_refused.py` |
| Any route or tool asked to run a command | It does not exist | `test_local_access.py` |

`privacy_audit.py` checks the repository itself: no personal folders, keys, model files or databases, no address outside this computer in the interface, and the security headers in place.

## What is not covered

- Weaknesses of Ollama, LM Studio, `llama.cpp`, the operating system or the graphics driver.
- A program that already runs with your own account.
- The memory limit of the document reader on macOS, where only the time is limited.
