"""Refuse Ollama cloud models: they answer on the loopback address but run on Ollama's servers.

`OLLAMA_NO_CLOUD=1` only reaches an Ollama started by Kryptos Core. When Ollama was already
running, the gateway asks it whether the requested model is remote before sending any text.
"""

from __future__ import annotations

from typing import Any

import httpx

CLOUD_MODEL_CODE = "cloud_model_refused"


def is_cloud_name(model: str) -> bool:
    """Return True for tags such as `name:cloud` and `name:120b-cloud`."""
    tag = model.strip().lower().rpartition(":")[2]
    return tag == "cloud" or tag.endswith("-cloud")


def is_cloud_entry(entry: Any) -> bool:
    """Return True when an `/api/tags` item or an `/api/show` answer describes a remote model."""
    if not isinstance(entry, dict):
        return False
    return bool(entry.get("remote_host") or entry.get("remote_model")) or is_cloud_name(str(entry.get("name") or ""))


def local_entries(tags_data: Any) -> list[dict[str, Any]]:
    """Return the `/api/tags` items that run on this computer."""
    models = tags_data.get("models") if isinstance(tags_data, dict) else None
    return [m for m in models or [] if isinstance(m, dict) and not is_cloud_entry(m)]


def refuse_cloud_model(base_url: str, model: Any) -> str | None:
    """Return why `model` must not receive any text, or None when it is local or not installed."""
    name = str(model or "").strip()
    if not name:
        return None
    refused = f"'{name}' runs on Ollama's servers, not on this computer. Kryptos Core only uses local models."
    if is_cloud_name(name):
        return refused
    try:
        with httpx.Client(base_url=base_url, timeout=10.0, trust_env=False) as client:
            resp = client.post("/api/show", json={"model": name})
        if resp.status_code in (400, 404):
            return None  # Not installed: the request itself will report it.
        if resp.status_code < 300:
            data = resp.json()
            if isinstance(data, dict):
                return refused if is_cloud_entry(data) else None
    except httpx.ConnectError:
        return None  # Ollama is closed: nothing can be sent.
    except (httpx.HTTPError, ValueError):
        pass
    return f"Could not confirm that '{name}' runs on this computer, so no text was sent. Try again."
