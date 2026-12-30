# Models

- The models that Kryptos Core can suggest and download are in [`config/model-catalog.json`](../config/model-catalog.json).
- To see which ones suit your computer, open **Models** in the interface, run `kryptos-core models list`, or run `scripts/setup-wizard.ps1` on Windows.

## Short names

Requests can use these names instead of the name of a model:

| Name | Model |
| :--- | :--- |
| `local-fast` | `LOCAL_FAST_MODEL` |
| `local-balanced` | `LOCAL_BALANCED_MODEL` |
| `local-heavy` | The active model of Colibri, the optional engine for large models |
| `auto` | Starts with `local-fast` and moves to a larger model if the answer fails, is empty or does not respect the requested format |

While neither `LOCAL_FAST_MODEL` nor `LOCAL_BALANCED_MODEL` is set, `auto`, `local-fast` and `local-balanced` use the first installed model that can answer.

## Example Modelfiles

[`modelfiles/`](modelfiles/README.md) has two examples for Ollama: `local-worker`, for structured answers and tools, and `local-general`, for conversation.

## Checking model files

Kryptos Core can compute the SHA-256 of the model files in `KRYPTOS_MODELS_DIR` and compare it with the value saved in `manifest.sha256.json`: in **Models**, or with `POST /api/models/verify`.
