"""One question to the local model, for the tools and screens that need a whole answer and not a stream."""

from __future__ import annotations

import re
from typing import Any

from ..engine.coordinator import (
    GatewayEngineError,
    ResolvedModelSpec,
    describe_backend_error,
    get_gateway_coordinator,
)
from .ledger import get_cost_ledger
from .usage import extract_usage

# Some community models close the reasoning without having opened it.
_THINK_RE = re.compile(r"\A(?:(?!<think>).)*?</think>|<think>.*?(?:</think>|\Z)", re.DOTALL | re.IGNORECASE)


def without_reasoning(text: str) -> str:
    """Return the answer without the reasoning that some models write before it."""
    return _THINK_RE.sub("", text).strip()


async def ask_local_model(
    model: str, messages: list[dict[str, str]], app_id: str, workflow_id: str | None = None, **options: Any
) -> tuple[ResolvedModelSpec, dict[str, Any]]:
    """Return the engine's answer. It never switches engine, and counts the usage under `app_id`."""
    ledger = get_cost_ledger()
    ledger.check_budget(app_id, workflow_id)
    coord = get_gateway_coordinator()
    try:
        spec = coord.resolve_model(model)
        await coord.ensure_tier(spec.tier, allow_tier_switch=False)
        spec = await coord.locate_model(spec)
    except GatewayEngineError as exc:
        raise RuntimeError(exc.message) from exc
    payload = {"model": spec.concrete_model, "messages": messages, "stream": False, **options}
    payload = {**coord.context_options(spec.backend_name), **payload}
    status, data = await coord.get_backend(spec.backend_name).chat_completions(payload)
    if status >= 400:
        raise RuntimeError(describe_backend_error(spec, status, data))
    prompt_tokens, completion_tokens = extract_usage(data, messages, "")
    ledger.record_usage(
        app_id, workflow_id, model_alias=spec.alias, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
    )
    return spec, data


def answer_text(data: dict[str, Any]) -> str:
    """Return what the model wrote, without its reasoning; empty when there is nothing."""
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    return without_reasoning(content) if isinstance(content, str) else ""
