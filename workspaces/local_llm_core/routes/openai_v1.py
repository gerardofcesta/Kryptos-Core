"""Unified OpenAI-Compatible Gateway routes (`/v1/health`, `/v1/models`, `/v1/chat/completions`, `/v1/embeddings`)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ..config import SETTINGS
from ..engine.backends import EngineHTTPError
from ..engine.coordinator import (
    GatewayEngineError,
    ResolvedModelSpec,
    describe_backend_error,
    get_gateway_coordinator,
)
from ..placeholders import Placeholders, mask_request
from ..prompt_firewall import is_prompt_firewall_enabled, redact_body
from ..services.ledger import BudgetExceededError, get_cost_ledger, parse_token_limit
from ..services.telemetry import (
    async_get_full_telemetry,
)
from ..services.usage import StreamUsage, estimate_prompt_tokens, extract_usage
from .cancellation import ClientDisconnectedError, until_disconnected
from .json_schema import validate_json_schema
from .stream_lines import LineSplitter, parse_event
from .stream_restore import StreamRestorer

router = APIRouter(prefix="/v1", tags=["openai-v1"])

_EARLY_ERROR_WAIT_SEC = 0.5

_CANONICAL_ALIASES: tuple[dict[str, Any], ...] = (
    {
        "id": "auto",
        "object": "model",
        "owned_by": "kryptos-core",
        "tier": "cascade",
        "description": "Cascade Router: starts on local-fast and escalates to local-balanced/local-heavy on schema/confidence failure.",
    },
    {
        "id": "local-fast",
        "object": "model",
        "owned_by": "kryptos-core",
        "tier": "fast",
        "context_window": 32768,
    },
    {
        "id": "local-balanced",
        "object": "model",
        "owned_by": "kryptos-core",
        "tier": "fast",
        "context_window": 16384,
    },
    {
        "id": "local-heavy",
        "object": "model",
        "owned_by": "kryptos-core",
        "tier": "heavy",
        "context_window": 16384,
    },
)


class ChatCompletionRequest(BaseModel):
    """OpenAI-compatible `/v1/chat/completions` request schema."""

    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[dict[str, Any]]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    response_format: dict[str, Any] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any = None
    escalate: bool = False
    confidence_threshold: float | None = None
    metadata: dict[str, Any] | None = None


class EmbeddingsRequest(BaseModel):
    """OpenAI-compatible `/v1/embeddings` request schema."""

    model_config = ConfigDict(extra="allow")

    model: str = "nomic-embed-text"
    input: str | list[str] | list[int] | list[list[int]]
    encoding_format: str | None = None


def _openai_error(
    status_code: int,
    message: str,
    *,
    error_type: str = "invalid_request_error",
    code: str = "error",
    retry_after: int | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    hdrs = {"X-Retention-Mode": "ephemeral"}
    if retry_after is not None:
        hdrs["Retry-After"] = str(retry_after)
    if headers:
        hdrs.update(headers)
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "code": code,
            }
        },
        headers=hdrs,
    )


def _parse_bool_header(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def invalid_request_response(errors: Sequence[Any]) -> JSONResponse:
    """Describe a request that does not fit the expected fields, the way OpenAI clients read it."""
    first = errors[0]
    param = None if first["type"] == "json_invalid" else ".".join(str(part) for part in first["loc"][1:]) or None
    message = f"{param}: {first['msg']}" if param else str(first["msg"])
    return JSONResponse(
        status_code=400,
        content={"error": {"message": message, "type": "invalid_request_error", "param": param, "code": "invalid_request"}},
        headers={"X-Retention-Mode": "ephemeral"},
    )


def _json_answer(status: int, content: dict[str, Any], headers: dict[str, str], firewall: Placeholders | None) -> JSONResponse:
    if firewall:
        content = firewall.restore_structure(content)
        headers = {**headers, **firewall.headers()}
    return JSONResponse(status_code=status, content=content, headers=headers)


def _resolve_retention_header(raw_val: str | None) -> str:
    # Zero-disk invariant: gateway always defaults to ephemeral and never persists prompts/replies.
    _ = raw_val
    return "ephemeral"


def _validate_response_format_content(
    content: str, response_format: dict[str, Any] | None
) -> tuple[bool, str]:
    if not response_format:
        return True, "ok"
    rf_type = str(response_format.get("type") or "text").lower()
    if rf_type == "text":
        return True, "ok"
    if rf_type in ("json_object", "json_schema"):
        cleaned = content.strip()
        try:
            parsed = json.loads(cleaned)
        except ValueError as exc:
            return False, f"invalid JSON: {exc}"
        if rf_type == "json_schema":
            js_wrap = response_format.get("json_schema") or {}
            schema = js_wrap.get("schema") if isinstance(js_wrap, dict) else None
            if isinstance(schema, dict):
                return validate_json_schema(parsed, schema)
        return True, "ok"
    return True, "ok"



def _extract_choice_info(resp_json: dict[str, Any]) -> tuple[str, str | None, bool]:
    choices = resp_json.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", None, False
    first = choices[0] if isinstance(choices[0], dict) else {}
    msg = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = str(msg.get("content") or "")
    has_tools = bool(msg.get("tool_calls"))
    finish_reason = first.get("finish_reason")
    return content, str(finish_reason) if finish_reason is not None else None, has_tools


def _needs_cascade_escalation(
    req: ChatCompletionRequest,
    request: Request,
    status_code: int,
    resp_json: dict[str, Any],
) -> tuple[bool, str]:
    if status_code >= 500 or "error" in resp_json:
        return True, "backend_error"
    if req.escalate or (req.metadata or {}).get("escalate") or _parse_bool_header(
        request.headers.get("x-escalate")
    ):
        return True, "explicit_escalation"

    content, finish_reason, has_tools = _extract_choice_info(resp_json)
    if not content.strip() and not has_tools:
        return True, "empty_response"

    if req.response_format:
        if finish_reason == "length":
            return True, "truncated_structured_output"
        ok_schema, reason = _validate_response_format_content(content, req.response_format)
        if not ok_schema:
            return True, f"schema_failure:{reason}"

    threshold = req.confidence_threshold if req.confidence_threshold is not None else 0.5
    raw_conf = resp_json.get("confidence")
    if isinstance(raw_conf, (int, float)) and float(raw_conf) < threshold:
        return True, "low_confidence"
    if content.strip().startswith("{"):
        try:
            obj = json.loads(content)
            if isinstance(obj, dict) and isinstance(obj.get("confidence"), (int, float)):
                if float(obj["confidence"]) < threshold:
                    return True, "low_confidence_payload"
        except ValueError:
            pass
    return False, "ok"


def _build_upstream_payload(
    req: ChatCompletionRequest,
    concrete_model: str,
    *,
    backend_name: str = "",
    fast_num_ctx: int | None = None,
) -> dict[str, Any]:
    data = req.model_dump(exclude_none=True)
    data["model"] = concrete_model
    # Strip gateway-only routing fields before forwarding upstream
    data.pop("escalate", None)
    data.pop("confidence_threshold", None)
    data.pop("metadata", None)

    if backend_name == "ollama" and fast_num_ctx and fast_num_ctx > 0:
        existing_opts = data.get("options")
        caller_has_ctx = (
            data.get("num_ctx") is not None
            or (isinstance(existing_opts, dict) and existing_opts.get("num_ctx") is not None)
        )
        if not caller_has_ctx:
            opts = dict(existing_opts) if isinstance(existing_opts, dict) else {}
            opts["num_ctx"] = int(fast_num_ctx)
            data["options"] = opts
    return data


@router.get("/health")
async def v1_health() -> dict[str, Any]:
    """Return Unified Gateway health, active tier, and backend status."""
    coord = get_gateway_coordinator()
    active_tier, telemetry = await asyncio.gather(
        coord.get_active_tier(),
        async_get_full_telemetry(),
    )
    return {
        "ok": True,
        "status": "ok",
        "gateway": "kryptos-core-v1",
        "retention_mode": "ephemeral",
        "active_tier": active_tier,
        "aliases": [item["id"] for item in _CANONICAL_ALIASES],
        "backends": telemetry.get("backends", {}),
    }


@router.get("/models")
async def v1_models() -> dict[str, Any]:
    """List canonical virtual aliases and live discovered backend models."""
    coord = get_gateway_coordinator()
    now_ts = int(time.time())
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for alias_meta in _CANONICAL_ALIASES:
        entry = dict(alias_meta)
        entry["created"] = now_ts
        entry["virtual"] = True
        if entry["id"] == "local-fast":
            entry["target_model"] = SETTINGS.fast_model
            entry["context_window"] = coord.get_fast_num_ctx()
        elif entry["id"] == "local-balanced":
            entry["target_model"] = SETTINGS.balanced_model
        elif entry["id"] == "local-heavy":
            entry["target_model"] = coord.get_heavy_model_id()
        items.append(entry)
        seen_ids.add(entry["id"])

    engines = (coord.ollama, coord.lmstudio, coord.llamacpp, coord.colibri)
    listings = await asyncio.gather(*(engine.list_models() for engine in engines))
    for engine, model_list in zip(engines, listings, strict=True):
        for mid in model_list:
            if mid not in seen_ids:
                seen_ids.add(mid)
                items.append(
                    {
                        "id": mid,
                        "object": "model",
                        "created": now_ts,
                        "owned_by": engine.name,
                        "virtual": False,
                    }
                )

    return {"object": "list", "data": items}


@router.post("/chat/completions")
async def v1_chat_completions(req: ChatCompletionRequest, request: Request) -> Response:
    """OpenAI-compatible `/v1/chat/completions` with Cascade Router, SSE keep-alive, and Cost Ledger."""
    if req.response_format is not None:
        rf_type = str(req.response_format.get("type") or "text").lower()
        if rf_type not in ("text", "json_object", "json_schema"):
            return _openai_error(
                400,
                f"Unsupported response_format.type: {rf_type!r}",
                code="invalid_response_format",
            )
        if rf_type == "json_schema":
            js_cfg = req.response_format.get("json_schema")
            if not isinstance(js_cfg, dict) or not isinstance(js_cfg.get("schema"), dict):
                return _openai_error(
                    400,
                    "response_format.json_schema.schema must be a JSON Schema object.",
                    code="invalid_json_schema",
                )

    app_id = request.headers.get("x-app-id", "default")
    workflow_id = request.headers.get("x-workflow-id", "default")
    req_budget_cap = parse_token_limit(request.headers.get("x-budget-max-tokens"))
    allow_tier_switch = _parse_bool_header(request.headers.get("x-allow-tier-switch"))
    retention_mode = _resolve_retention_header(request.headers.get("x-retention-mode"))
    escalate_tier_hdr = (request.headers.get("x-escalate-tier") or "").strip().lower()
    body, firewall = await mask_request(request.headers, req.model_dump(exclude_unset=True))
    if firewall:
        req = ChatCompletionRequest.model_validate(body)

    ledger = get_cost_ledger()
    try:
        ledger.check_budget(app_id, workflow_id, req_budget_cap)
    except BudgetExceededError as exc:
        return _openai_error(
            429,
            exc.detail,
            error_type="rate_limit_exceeded",
            code="budget_exceeded",
        )

    coord = get_gateway_coordinator()
    try:
        resolved = coord.resolve_model(req.model)
    except GatewayEngineError as exc:
        return _openai_error(
            exc.status_code,
            exc.message,
            error_type=exc.error_type,
            code=exc.code,
            retry_after=exc.retry_after,
        )

    if req.stream:
        return await _handle_streaming_chat(
            req=req,
            request=request,
            resolved=resolved,
            allow_tier_switch=allow_tier_switch,
            escalate_tier_hdr=escalate_tier_hdr,
            app_id=app_id,
            workflow_id=workflow_id,
            retention_mode=retention_mode,
            firewall=firewall,
        )

    return await _handle_sync_chat(
        req=req,
        request=request,
        resolved=resolved,
        allow_tier_switch=allow_tier_switch,
        escalate_tier_hdr=escalate_tier_hdr,
        app_id=app_id,
        workflow_id=workflow_id,
        retention_mode=retention_mode,
        req_budget_cap=req_budget_cap,
        firewall=firewall,
    )


def _stream_error(spec: ResolvedModelSpec, exc: Exception) -> tuple[int, dict[str, Any]]:
    """Return the HTTP status and the OpenAI-style body for a stream that failed."""
    if isinstance(exc, GatewayEngineError):
        return exc.status_code, {"error": {"message": exc.message, "type": exc.error_type, "code": exc.code}}
    if isinstance(exc, EngineHTTPError):
        if exc.status_code == 404:
            return 404, _explain_missing_model(spec, 404, exc.data)
        error = exc.data.get("error")
        known = error if isinstance(error, dict) else {}
        return exc.status_code, {
            "error": {
                "message": str(exc),
                "type": known.get("type") or "backend_error",
                "code": known.get("code") or "backend_error",
            }
        }
    message = f"Backend '{spec.backend_name}' unreachable: {exc}"
    return 503, {"error": {"message": message, "type": "service_unavailable", "code": "backend_unreachable"}}


def _explain_missing_model(spec: ResolvedModelSpec, status: int, data: dict[str, Any]) -> dict[str, Any]:
    if status != 404:
        return data
    return {"error": {"message": describe_backend_error(spec, status, data), "type": "not_found_error", "code": "model_not_found"}}


async def _handle_streaming_chat(
    *,
    req: ChatCompletionRequest,
    request: Request,
    resolved: ResolvedModelSpec,
    allow_tier_switch: bool,
    escalate_tier_hdr: str,
    app_id: str,
    workflow_id: str,
    retention_mode: str,
    firewall: Placeholders | None,
) -> Response:
    coord = get_gateway_coordinator()
    ledger = get_cost_ledger()

    target_spec = resolved
    if resolved.alias == "auto":
        if escalate_tier_hdr in ("heavy", "local-heavy"):
            target_spec = coord.resolve_model("local-heavy")
        elif escalate_tier_hdr in ("balanced", "local-balanced"):
            target_spec = coord.resolve_model("local-balanced")
        else:
            target_spec = coord.resolve_model("local-fast")

    active_tier = await coord.confirm_active_tier(target_spec.tier)
    needs_switch = active_tier != target_spec.tier

    if needs_switch:
        if not allow_tier_switch:
            if target_spec.tier == "heavy" or active_tier in ("fast", "heavy"):
                return _openai_error(
                    409,
                    (
                        f"Automatic tier switch from '{active_tier}' to '{target_spec.tier}' is disabled. "
                        "Pass header 'X-Allow-Tier-Switch: true' to authorize cold-swap."
                    ),
                    error_type="conflict_error",
                    code="tier_switch_not_allowed",
                )
            return _openai_error(
                503,
                f"Target tier '{target_spec.tier}' is offline.",
                error_type="service_unavailable",
                code="backend_offline",
                retry_after=5,
            )


    async def sse_generator() -> AsyncIterator[bytes]:
        t_start = time.perf_counter()
        usage = StreamUsage()
        splitter = LineSplitter()
        restorer = StreamRestorer(firewall) if firewall and firewall.restore else None
        stream_aiter: AsyncIterator[bytes] | None = None
        first_task: asyncio.Task[bytes] | None = None
        started = False

        def _elapsed_ms() -> int:
            return max(0, int((time.perf_counter() - t_start) * 1000))

        def _read(lines: list[bytes]) -> bytes:
            for line in lines:
                if event := parse_event(line):
                    usage.read(event)
            return b"".join(map(restorer.read, lines) if restorer else lines)

        try:
            if needs_switch:
                started = True
                yield f": stage=checking-backend\n: elapsed_ms={_elapsed_ms()}\n\n".encode()
                yield f": switching-tier {target_spec.tier}\n: stage=loading-model\n: elapsed_ms={_elapsed_ms()}\n\n".encode()
                switch_task = asyncio.create_task(
                    coord.ensure_tier(target_spec.tier, allow_tier_switch=True)
                )
                while not switch_task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(switch_task), timeout=1.0)
                    except TimeoutError:
                        yield (
                            f": switching-tier {target_spec.tier}\n"
                            f": stage=loading-model\n"
                            f": elapsed_ms={_elapsed_ms()}\n\n"
                        ).encode()
                await switch_task

            located = await coord.locate_model(target_spec)
            upstream_payload = _build_upstream_payload(
                req,
                located.concrete_model,
                backend_name=located.backend_name,
                fast_num_ctx=coord.get_fast_num_ctx(),
            )
            stream_aiter = coord.get_backend(located.backend_name).chat_completions_stream(upstream_payload).__aiter__()
            first_task = asyncio.create_task(stream_aiter.__anext__())
            if not needs_switch:
                # Nothing has been sent yet: an error that comes at once can still use its own HTTP status.
                await asyncio.wait({first_task}, timeout=_EARLY_ERROR_WAIT_SEC)
                failure = first_task.exception() if first_task.done() else None
                if failure is not None and not isinstance(failure, StopAsyncIteration):
                    raise failure
                started = True
                yield f": stage=checking-backend\n: elapsed_ms={_elapsed_ms()}\n\n".encode()
                yield f": stage=loading-model\n: elapsed_ms={_elapsed_ms()}\n\n".encode()
            yield f": stage=prefilling\n: elapsed_ms={_elapsed_ms()}\n\n".encode()

            wait_ticks = 0
            next_heartbeat = 1.0 if needs_switch else 1.0 - _EARLY_ERROR_WAIT_SEC
            while not first_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(first_task), timeout=next_heartbeat)
                except TimeoutError:
                    next_heartbeat = 1.0
                    wait_ticks += 1
                    hb_stage = "loading-model" if (not needs_switch and wait_ticks <= 2) else "prefilling"
                    yield f": stage={hb_stage}\n: elapsed_ms={_elapsed_ms()}\n\n".encode()

            try:
                first_chunk = await first_task
            except StopAsyncIteration:
                first_chunk = None
            finally:
                first_task = None

            yield f": stage=streaming\n: elapsed_ms={_elapsed_ms()}\n\n".encode()

            if first_chunk is not None:
                yield _read(splitter.feed(first_chunk))

            async for raw_chunk in stream_aiter:
                if lines := splitter.feed(raw_chunk):
                    yield _read(lines)
            if rest := splitter.rest():
                yield _read([rest])
            if restorer and (held := restorer.finish()):
                yield held
            usage.finished = True
        except Exception as exc:
            if not isinstance(exc, (GatewayEngineError, EngineHTTPError)):
                coord.forget_status()
            if not started:
                raise
            if restorer and (held := restorer.finish()):
                yield held
            if isinstance(exc, (GatewayEngineError, EngineHTTPError)):
                _, err_payload = _stream_error(target_spec, exc)
            else:
                err_payload = {"error": {"message": str(exc), "type": "backend_error", "code": "stream_error"}}
            yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\ndata: [DONE]\n\n".encode()
        finally:
            if first_task is not None and not first_task.done():
                first_task.cancel()
            if stream_aiter is not None:
                aclose_fn = getattr(stream_aiter, "aclose", None)
                if callable(aclose_fn):
                    try:
                        await aclose_fn()
                    except Exception:
                        pass
            if used := usage.totals(estimate_prompt_tokens(req.messages)):
                ledger.record_usage(
                    app_id,
                    workflow_id,
                    model_alias=target_spec.alias,
                    prompt_tokens=used[0],
                    completion_tokens=used[1],
                )

    stream_headers = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "X-Accel-Buffering": "no",
        "X-Retention-Mode": retention_mode,
        "X-Resolved-Model": target_spec.alias,
        **(firewall.headers(streaming=True) if firewall else {}),
    }

    events = sse_generator()
    try:
        first_event = await anext(events)
    except Exception as exc:
        status, err_payload = _stream_error(target_spec, exc)
        return _json_answer(status, err_payload, stream_headers, firewall)

    async def all_events() -> AsyncIterator[bytes]:
        async with contextlib.aclosing(events):
            yield first_event
            async for event in events:
                yield event

    return StreamingResponse(
        all_events(),
        media_type="text/event-stream; charset=utf-8",
        headers=stream_headers,
    )


async def _handle_sync_chat(
    *,
    req: ChatCompletionRequest,
    request: Request,
    resolved: ResolvedModelSpec,
    allow_tier_switch: bool,
    escalate_tier_hdr: str,
    app_id: str,
    workflow_id: str,
    retention_mode: str,
    req_budget_cap: int | None,
    firewall: Placeholders | None,
) -> Response:
    coord = get_gateway_coordinator()
    ledger = get_cost_ledger()

    if resolved.alias != "auto":
        try:
            switched = await coord.ensure_tier(resolved.tier, allow_tier_switch=allow_tier_switch)
        except GatewayEngineError as exc:
            return _openai_error(
                exc.status_code,
                exc.message,
                error_type=exc.error_type,
                code=exc.code,
                retry_after=exc.retry_after,
            )

        resolved = await coord.locate_model(resolved)
        backend = coord.get_backend(resolved.backend_name)
        upstream_payload = _build_upstream_payload(
            req,
            resolved.concrete_model,
            backend_name=resolved.backend_name,
            fast_num_ctx=coord.get_fast_num_ctx(),
        )
        try:
            status_code, resp_json = await until_disconnected(request, backend.chat_completions(upstream_payload))
        except ClientDisconnectedError:
            raise
        except Exception as exc:
            coord.forget_status()
            return _openai_error(
                503,
                f"Backend '{resolved.backend_name}' unreachable: {exc}",
                error_type="service_unavailable",
                code="backend_unreachable",
            )

        resp_json = _explain_missing_model(resolved, status_code, resp_json)
        content, _, _ = _extract_choice_info(resp_json)
        if status_code < 400:
            p_tok, c_tok = extract_usage(resp_json, req.messages, content)
            ledger.record_usage(
                app_id,
                workflow_id,
                model_alias=resolved.alias,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
            )

        schema_ok, _ = _validate_response_format_content(content, req.response_format)
        resp_headers = {
            "X-Retention-Mode": retention_mode,
            "X-Resolved-Model": resolved.alias,
            "X-Active-Tier": resolved.tier,
            "X-Tier-Switched": "true" if switched else "false",
            "X-Schema-Valid": "true" if schema_ok else "false",
        }
        # Restored only now: the schema that the model was given has the placeholders in it, too.
        return _json_answer(status_code, resp_json, resp_headers, firewall)

    # Cascade Router (`model == "auto"`)
    if escalate_tier_hdr in ("heavy", "local-heavy"):
        chain_aliases = ["local-heavy"]
    elif escalate_tier_hdr in ("balanced", "local-balanced"):
        chain_aliases = ["local-balanced", "local-heavy"]
    else:
        chain_aliases = ["local-fast", "local-balanced", "local-heavy"]

    last_status = 503
    last_json: dict[str, Any] = {"error": {"message": "No cascade step executed", "type": "server_error"}}
    first_alias = chain_aliases[0]
    chosen_alias = first_alias
    last_reason = "ok"
    first_missing: dict[str, Any] | None = None
    counted = False
    asked: set[tuple[str, str]] = set()

    for idx, candidate_alias in enumerate(chain_aliases):
        try:
            ledger.check_budget(app_id, workflow_id, req_budget_cap)
        except BudgetExceededError as exc:
            return _openai_error(
                429,
                exc.detail,
                error_type="rate_limit_exceeded",
                code="budget_exceeded",
                )

        spec = coord.resolve_model(candidate_alias)
        try:
            await coord.ensure_tier(spec.tier, allow_tier_switch=allow_tier_switch)
        except GatewayEngineError as exc:
            if idx == 0:
                return _openai_error(
                    exc.status_code,
                    exc.message,
                    error_type=exc.error_type,
                    code=exc.code,
                    retry_after=exc.retry_after,
                )
            # The heavy tier is off: the last answer, or the last real error, says more than this refusal.
            return _json_answer(
                last_status,
                last_json,
                {
                    "X-Retention-Mode": retention_mode,
                    "X-Resolved-Model": chosen_alias,
                    "X-Cascade-Attempts": str(len(asked)),
                    "X-Cascade-Escalated-From": first_alias,
                    "X-Cascade-Reason": last_reason,
                    "X-Cascade-Heavy-Blocked": exc.code,
                },
                firewall,
            )

        spec = await coord.locate_model(spec)
        if (spec.backend_name, spec.concrete_model) in asked:
            continue  # with one model installed, two names lead to it: a second try gives no better answer
        asked.add((spec.backend_name, spec.concrete_model))
        backend = coord.get_backend(spec.backend_name)
        upstream_payload = _build_upstream_payload(
            req,
            spec.concrete_model,
            backend_name=spec.backend_name,
            fast_num_ctx=coord.get_fast_num_ctx(),
        )
        try:
            status_code, resp_json = await until_disconnected(request, backend.chat_completions(upstream_payload))
        except ClientDisconnectedError:
            raise
        except Exception as exc:
            coord.forget_status()
            status_code = 503
            resp_json = {
                "error": {
                    "message": f"Backend '{spec.backend_name}' unreachable: {exc}",
                    "type": "service_unavailable",
                }
            }

        if status_code < 400:
            content, _, _ = _extract_choice_info(resp_json)
            p_tok, c_tok = extract_usage(resp_json, req.messages, content)
            ledger.record_usage(
                app_id,
                workflow_id,
                model_alias=spec.alias,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                retries=1 if idx > 0 else 0,
                escalated=idx > 0,
                count_request=not counted,
            )
            counted = True

        if status_code == 404 and first_missing is None:
            first_missing = _explain_missing_model(spec, status_code, resp_json)
        last_status = status_code
        # When no model of the cascade is installed, report the first one: it is the one to configure.
        last_json = first_missing if status_code == 404 and first_missing is not None else resp_json
        chosen_alias = spec.alias

        escalate_needed, reason = _needs_cascade_escalation(req, request, status_code, resp_json)
        last_reason = reason
        if not escalate_needed:
            hdrs = {
                "X-Retention-Mode": retention_mode,
                "X-Resolved-Model": chosen_alias,
                "X-Cascade-Attempts": str(len(asked)),
                "X-Cascade-Reason": reason,
            }
            if idx > 0:
                hdrs["X-Cascade-Escalated-From"] = first_alias
            return _json_answer(status_code, resp_json, hdrs, firewall)

    hdrs = {
        "X-Retention-Mode": retention_mode,
        "X-Resolved-Model": chosen_alias,
        "X-Cascade-Attempts": str(len(asked)),
        "X-Cascade-Reason": last_reason,
    }
    if len(asked) > 1:
        hdrs["X-Cascade-Escalated-From"] = first_alias
    return _json_answer(last_status, last_json, hdrs, firewall)


@router.post("/embeddings")
async def v1_embeddings(req: EmbeddingsRequest, request: Request) -> Response:
    """OpenAI-compatible `/v1/embeddings` endpoint with Cost/Token Ledger enforcement."""
    app_id = request.headers.get("x-app-id", "default")
    workflow_id = request.headers.get("x-workflow-id", "default")
    req_budget_cap = parse_token_limit(request.headers.get("x-budget-max-tokens"))
    allow_tier_switch = _parse_bool_header(request.headers.get("x-allow-tier-switch"))
    retention_mode = _resolve_retention_header(request.headers.get("x-retention-mode"))

    ledger = get_cost_ledger()
    try:
        ledger.check_budget(app_id, workflow_id, req_budget_cap)
    except BudgetExceededError as exc:
        return _openai_error(
            429,
            exc.detail,
            error_type="rate_limit_exceeded",
            code="budget_exceeded",
        )

    coord = get_gateway_coordinator()
    raw_model = (req.model or "").strip()
    if raw_model.lower() in ("", "auto", "local-fast", "local-balanced"):
        raw_model = SETTINGS.embedding_model

    try:
        spec = coord.resolve_model(raw_model)
        await coord.ensure_tier(spec.tier, allow_tier_switch=allow_tier_switch)
        spec = await coord.locate_model(spec)
    except GatewayEngineError as exc:
        return _openai_error(
            exc.status_code,
            exc.message,
            error_type=exc.error_type,
            code=exc.code,
            retry_after=exc.retry_after,
        )

    backend = coord.get_backend(spec.backend_name)
    payload = req.model_dump(exclude_none=True)
    payload["model"] = spec.concrete_model
    resp_headers = {
        "X-Retention-Mode": retention_mode,
        "X-Resolved-Model": spec.concrete_model,
    }
    if is_prompt_firewall_enabled(request.headers.get("x-prompt-firewall")):
        payload, redactions = await asyncio.to_thread(redact_body, payload)
        resp_headers |= {"X-Prompt-Firewall": "active", "X-Prompt-Firewall-Redactions": str(redactions)}

    try:
        status_code, resp_json = await until_disconnected(request, backend.embeddings(payload))
    except ClientDisconnectedError:
        raise
    except Exception as exc:
        return _openai_error(
            503,
            f"Embeddings backend unreachable: {exc}",
            error_type="service_unavailable",
            code="backend_unreachable",
        )

    if status_code < 400:
        usage = resp_json.get("usage") if isinstance(resp_json.get("usage"), dict) else {}
        raw_in = req.input
        in_chars = (
            len(raw_in)
            if isinstance(raw_in, str)
            else sum(len(str(item)) for item in raw_in)
        )
        prompt_tokens = int(usage.get("prompt_tokens") or max(1, in_chars // 4))
        ledger.record_usage(
            app_id,
            workflow_id,
            model_alias=spec.alias,
            prompt_tokens=prompt_tokens,
            completion_tokens=0,
        )

    return JSONResponse(
        status_code=status_code,
        content=resp_json,
        headers=resp_headers,
    )
