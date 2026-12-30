# Source code

- [`local_llm_core/`](local_llm_core): the program. Gateway, command line, desktop window, engines, document search and redaction filter, with their tests in `local_llm_core/tests/`.
- [`offline-chat/`](offline-chat/README.md): the web page. The source is in `web/src`, the compiled files that the gateway serves are in `web/dist`. `server.py` starts the same gateway for the Windows scripts.
- [`tests/`](tests): tests that cover several parts together, such as the first start, access and releases.

Run every test from the root of the repository:

```
uv run --extra dev --extra ocr pytest -q
```
