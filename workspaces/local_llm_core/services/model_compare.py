"""Compare models already installed in Ollama, one at a time, on the computer of the user.

Nothing is written to disk: results, questions and answers live in the stream that carries them.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from .. import __version__
from ..cloud_guard import is_cloud_entry, local_entries
from ..engine.backends import build_loopback_async_client
from ..prompt_firewall import is_prompt_firewall_enabled, redact_messages
from . import memory_fit
from .compare_tests import QualityTest
from .local_answer import without_reasoning
from .telemetry import get_gpu_telemetry, get_ram_telemetry

SPEED_ROUNDS = 3
_SPEED_TOKENS = 128
_QUALITY_TOKENS = 400
_ANSWER_CHARS = 1000
_FREE_MEMORY_WAIT_S = 10.0
_NS = 1e9
_SPEED_TEXT = (
    "The river port was rebuilt in stages. First the quay was raised, then the cranes were moved, and at last "
    "the two warehouses were joined by a covered passage. Each stage was paid for by a different council. "
) * 12
_LABELS = {
    "json": "Valid JSON",
    "citation": "Right page cited",
    "not_found": "Says when the answer is missing",
    "extraction": "Amounts and dates",
    "instructions": "Instructions followed",
    "custom": "Own questions",
}

Event = dict[str, Any]


class CompareError(Exception):
    """Why a comparison, or one model of it, did not go on."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _full_name(name: str) -> str:
    return (name if ":" in name.rpartition("/")[2] else f"{name}:latest").lower()


def _summary(samples: Sequence[float], digits: int) -> dict[str, Any] | None:
    """Median with its spread: one number alone would hide how much the measures differ."""
    if not samples:
        return None
    return {
        "median": round(statistics.median(samples), digits),
        "min": round(min(samples), digits),
        "max": round(max(samples), digits),
        "samples": [round(value, digits) for value in samples],
    }


class ModelComparison:
    """One run. `events()` drives it; closing the stream or calling `cancel()` stops it."""

    def __init__(
        self,
        base_url: str,
        models: Sequence[str],
        tests: Sequence[QualityTest],
        *,
        measure_speed: bool = True,
        num_ctx: int = 4096,
        unload_others: bool = False,
    ) -> None:
        self.base_url = base_url
        self.models = list(dict.fromkeys(_full_name(model) for model in models))
        self.tests = list(tests)
        self.measure_speed = measure_speed
        self.num_ctx = num_ctx
        self.unload_others = unload_others
        self.engine_version: str | None = None
        self.results: list[dict[str, Any]] = []
        self._installed: dict[str, dict[str, Any]] = {}
        self._queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._cancelled = False
        self._created_at = time.monotonic()

    # --- Before starting -------------------------------------------------------------------------

    async def check(self) -> None:
        """Refuse a comparison that cannot start, before the stream begins."""
        try:
            async with self._client(10.0) as client:
                self.engine_version = str((await client.get("/api/version")).json().get("version") or "") or None
                tags = (await client.get("/api/tags")).json()
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise CompareError("backend_offline", "Ollama does not answer: open it and try again.") from exc
        self._installed = {_full_name(str(entry.get("name"))): entry for entry in local_entries(tags)}
        if missing := [model for model in self.models if model not in self._installed]:
            raise CompareError("model_not_found", f"Not installed on this computer: {', '.join(missing)}.")

    # --- The stream ------------------------------------------------------------------------------

    async def events(self) -> AsyncIterator[Event | None]:
        """Yield the progress; `None` every few quiet seconds, so that a closed page is noticed."""
        if self._cancelled:
            return
        self._task = asyncio.create_task(self._run())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(self._queue.get(), 5.0)
                except TimeoutError:
                    if self._task.done():
                        return
                    yield None
                    continue
                if event is None:
                    return
                yield event
        finally:
            self.cancel()

    def cancel(self) -> None:
        """Stop once: a second signal would interrupt the unloading of the model."""
        if not self._cancelled:
            self._cancelled = True
            if self._task:
                self._task.cancel()

    @property
    def active(self) -> bool:
        if self._task is None:
            # Accepted, but its stream has not been opened: it does not block the next one for long.
            return not self._cancelled and time.monotonic() - self._created_at < 30.0
        return not self._task.done()

    def _emit(self, stage: str, **data: Any) -> None:
        self._queue.put_nowait({"stage": stage, **data})

    async def _run(self) -> None:
        stage = "completed"
        try:
            async with self._client(600.0) as client:
                self._emit(
                    "started",
                    models=self.models,
                    quality_tests=len(self.tests),
                    speed_rounds=SPEED_ROUNDS if self.measure_speed else 0,
                )
                for index, model in enumerate(self.models, start=1):
                    self._emit("model_started", model=model, index=index, total=len(self.models))
                    await self._one_model(client, model)
        except asyncio.CancelledError:
            stage = "cancelled"
        except Exception as exc:  # noqa: BLE001
            self._emit("error", code="compare_failed", error=str(exc) or type(exc).__name__)
            stage = "failed"
        hardware = await asyncio.to_thread(self._hardware)
        self._emit(
            stage,
            results=self.results,
            hardware=hardware,
            engine_version=self.engine_version,
            card_markdown=self._card(hardware),
        )
        self._queue.put_nowait(None)

    # --- One model -------------------------------------------------------------------------------

    async def _one_model(self, client: httpx.AsyncClient, model: str) -> None:
        entry = self._installed[model]
        details = entry.get("details") if isinstance(entry.get("details"), dict) else {}
        result: dict[str, Any] = {
            "model": model,
            "status": "ok",
            "quantization": details.get("quantization_level"),
            "parameters": details.get("parameter_size"),
            "size_gb": round(int(entry.get("size") or 0) / 1024**3, 2),
            "num_ctx": self.num_ctx,
        }
        self.results.append(result)
        touched = False
        try:
            shown = await self._post(client, "/api/show", {"model": model})
            capabilities = shown.get("capabilities")
            if is_cloud_entry(shown):
                raise CompareError("cloud_model_refused", "It runs on Ollama's servers, not on this computer.")
            if isinstance(capabilities, list) and "completion" not in capabilities:
                raise CompareError("not_a_chat_model", "It does not write text: it only prepares documents for search.")
            thinks = isinstance(capabilities, list) and "thinking" in capabilities
            if thinks:
                result["thinking"] = "off"

            self._emit("progress", model=model, phase="freeing_memory")
            await self._free_memory(client, model)
            await self._check_memory(client, model, shown)

            self._emit("progress", model=model, phase="loading")
            touched = True
            started = time.perf_counter()
            await self._post(client, "/api/generate", {"model": model, "stream": False, **self._options()})
            result["load_s"] = round(time.perf_counter() - started, 2)
            result["memory"] = await self._memory_of(client, model)

            if self.measure_speed:
                await self._speed(client, model, thinks, result)
            if self.tests:
                await self._quality(client, model, thinks, result)
        except asyncio.CancelledError:
            result["status"] = "cancelled"
            raise
        except CompareError as exc:
            result.update(status="skipped" if not touched else "error", code=exc.code, error=str(exc))
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            result.update(status="error", code="engine_error", error=str(exc) or type(exc).__name__)
        finally:
            if touched:
                # A cancelled task can still wait here: the next program finds the memory free.
                await self._unload(client, model)
            self._emit("model_finished", model=model, result=result)

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return build_loopback_async_client(self.base_url, timeout=timeout)

    def _options(self, tokens: int = 1) -> dict[str, Any]:
        options = {"num_ctx": self.num_ctx, "num_predict": tokens, "temperature": 0, "seed": 42}
        return {"options": options, "keep_alive": "10m"}

    async def _post(self, client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = await client.post(path, json=body)
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400 or not isinstance(data, dict) or data.get("error"):
            reason = data.get("error") if isinstance(data, dict) else None
            raise CompareError("engine_error", f"Ollama answered: {reason or f'HTTP {resp.status_code}'}")
        return data

    async def _loaded(self, client: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
        running = (await client.get("/api/ps")).json()
        return {_full_name(str(entry.get("name"))): entry for entry in local_entries(running)}

    async def _unload(self, client: httpx.AsyncClient, model: str) -> None:
        try:
            await client.post("/api/generate", json={"model": model, "keep_alive": 0}, timeout=30.0)
            deadline = time.monotonic() + _FREE_MEMORY_WAIT_S
            while model in await self._loaded(client) and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
        except (httpx.HTTPError, ValueError):
            pass  # The check on free memory decides whether the next model can start.

    async def _free_memory(self, client: httpx.AsyncClient, model: str) -> None:
        """Unload the models of this comparison; those of others only with the consent of the user."""
        for loaded in await self._loaded(client):
            if loaded in self.models or self.unload_others:
                await self._unload(client, loaded)

    async def _check_memory(self, client: httpx.AsyncClient, model: str, shown: dict[str, Any]) -> None:
        info = shown.get("model_info")
        weights = int(self._installed[model].get("size") or 0) / 1024**3
        geometry = memory_fit.geometry_from_gguf(info) if isinstance(info, dict) else None
        geometry = geometry or memory_fit.geometry_from_weights(weights)
        # f16 is what Ollama uses unless told otherwise, and the larger of the two.
        needed = memory_fit.needed_gb(weights, geometry, self.num_ctx, "f16", memory_fit.ENGINE_BUFFERS_GB)
        deadline = time.monotonic() + _FREE_MEMORY_WAIT_S
        while True:
            where, free = await asyncio.to_thread(self._free_memory_gb)
            if free >= needed:
                return
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.5)  # Drivers give the memory back a moment after the engine.
        others = [name for name in await self._loaded(client) if name != model]
        hint = f" In memory now: {', '.join(others)}." if others else ""
        raise CompareError(
            "not_enough_memory",
            f"It needs about {needed:.1f} GB of {where} and {free:.1f} GB are free. "
            f"Close the programs that use it, or choose a smaller model.{hint}",
        )

    @staticmethod
    def _free_memory_gb() -> tuple[str, float]:
        gpu = get_gpu_telemetry()
        if gpu.get("available") and gpu.get("vramKnown", True) and float(gpu.get("vramTotalGb") or 0) > 0:
            return "video memory", float(gpu.get("vramFreeGb") or 0.0)
        return "RAM", float(get_ram_telemetry().get("freeGb") or 0.0)

    async def _memory_of(self, client: httpx.AsyncClient, model: str) -> dict[str, float] | None:
        entry = (await self._loaded(client)).get(model)
        if entry is None:
            return None
        total, video = int(entry.get("size") or 0), int(entry.get("size_vram") or 0)
        return {"total_gb": round(total / 1024**3, 2), "video_gb": round(video / 1024**3, 2)}

    # --- Measures --------------------------------------------------------------------------------

    def _chat_body(self, model: str, prompt: str, tokens: int, thinks: bool) -> dict[str, Any]:
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        if is_prompt_firewall_enabled():
            messages, _ = redact_messages(messages)
        body = {"model": model, "messages": messages, **self._options(tokens)}
        return {**body, "think": False} if thinks else body

    async def _speed(self, client: httpx.AsyncClient, model: str, thinks: bool, result: dict[str, Any]) -> None:
        self._emit("progress", model=model, phase="warm_up")
        await self._timed_chat(client, model, 0, thinks)
        rounds: list[dict[str, float]] = []
        for number in range(1, SPEED_ROUNDS + 1):
            self._emit("progress", model=model, phase="speed", step=number, of=SPEED_ROUNDS)
            rounds.append(await self._timed_chat(client, model, number, thinks))
        result["speed"] = {
            name: _summary([values[name] for values in rounds if name in values], digits)
            for name, digits in (("first_token_ms", 0), ("read_tok_s", 1), ("write_tok_s", 1))
        }

    async def _timed_chat(self, client: httpx.AsyncClient, model: str, number: int, thinks: bool) -> dict[str, float]:
        # The number comes first: an identical beginning would be remembered and not read again.
        prompt = f"Text {number}. {_SPEED_TEXT}\n\nContinue this text with a long description of the port."
        body = {**self._chat_body(model, prompt, _SPEED_TOKENS, thinks), "stream": True}
        started = time.perf_counter()
        values: dict[str, float] = {}
        last: dict[str, Any] = {}
        async with client.stream("POST", "/api/chat", json=body) as resp:
            if resp.status_code >= 400:
                raise CompareError("engine_error", f"Ollama answered: HTTP {resp.status_code}")
            async for line in resp.aiter_lines():
                last = json.loads(line) if line.strip() else {}
                if last.get("error"):
                    raise CompareError("engine_error", f"Ollama answered: {last['error']}")
                message = last.get("message") or {}
                if "first_token_ms" not in values and (message.get("content") or message.get("thinking")):
                    values["first_token_ms"] = (time.perf_counter() - started) * 1000.0
        if not last.get("done"):
            raise CompareError("interrupted", "The answer stopped before the end.")
        for name, count, duration in (
            ("read_tok_s", "prompt_eval_count", "prompt_eval_duration"),
            ("write_tok_s", "eval_count", "eval_duration"),
        ):
            if last.get(count) and last.get(duration):
                values[name] = last[count] / (last[duration] / _NS)
        return values

    async def _quality(self, client: httpx.AsyncClient, model: str, thinks: bool, result: dict[str, Any]) -> None:
        by_kind: dict[str, dict[str, int]] = {}
        answers: list[dict[str, Any]] = []
        result["quality"] = {"passed": 0, "total": 0, "by_kind": by_kind, "answers": answers}
        for number, test in enumerate(self.tests, start=1):
            self._emit("progress", model=model, phase="quality", step=number, of=len(self.tests))
            body = {**self._chat_body(model, test.prompt, _QUALITY_TOKENS, thinks), "stream": False}
            message = (await self._post(client, "/api/chat", body)).get("message") or {}
            answer = without_reasoning(str(message.get("content") or ""))
            passed = test.check(answer)
            score = by_kind.setdefault(test.kind, {"passed": 0, "total": 0})
            for counter in (score, result["quality"]):
                counter["passed"] += passed
                counter["total"] += 1
            answers.append(
                {
                    "id": test.id,
                    "kind": test.kind,
                    "language": test.language,
                    "passed": passed,
                    "answer": answer[:_ANSWER_CHARS],
                }
            )

    # --- The card to share -----------------------------------------------------------------------

    @staticmethod
    def _hardware() -> dict[str, Any]:
        gpu = get_gpu_telemetry()
        known = gpu.get("available") and gpu.get("vramKnown", True)
        return {
            "gpu": gpu.get("name") if gpu.get("available") else None,
            "vram_gb": gpu.get("vramTotalGb") if known else None,
            "ram_gb": get_ram_telemetry().get("totalGb"),
        }

    def _card(self, hardware: dict[str, Any]) -> str:
        """Only hardware, versions, models and results: no questions, answers, names or folders."""
        kinds = list(dict.fromkeys(test.kind for test in self.tests))
        header = ["Model", "Quantization", "Memory", "Loading", "First token", "Reading", "Writing"]
        rows = [[*header, *(_LABELS[kind] for kind in kinds)]]
        for result in self.results:
            memory, speed = result.get("memory"), result.get("speed") or {}
            quality = (result.get("quality") or {}).get("by_kind", {})
            rows.append(
                [
                    f"{result['model']}" if result["status"] == "ok" else f"{result['model']} ({result['status']})",
                    str(result.get("quantization") or "unknown"),
                    f"{memory['total_gb']} GB ({memory['video_gb']} on the card)" if memory else "-",
                    f"{result['load_s']} s" if "load_s" in result else "-",
                    _cell(speed.get("first_token_ms"), "ms"),
                    _cell(speed.get("read_tok_s"), "tok/s"),
                    _cell(speed.get("write_tok_s"), "tok/s"),
                    *(f"{quality[kind]['passed']} of {quality[kind]['total']}" if kind in quality else "-" for kind in kinds),
                ]
            )
        gpu = f"{hardware['gpu']} ({hardware['vram_gb'] or 'unknown'} GB)" if hardware["gpu"] else "no graphics card"
        table = ["| " + " | ".join(cell.replace("|", "/") for cell in row) + " |" for row in rows]
        table.insert(1, "|" + " :--- |" * len(rows[0]))
        versions = f"Kryptos Core {__version__} · Ollama {self.engine_version or 'unknown'} · context {self.num_ctx}"
        note = (
            f"Speeds: median of {SPEED_ROUNDS} measures after a warm-up (lowest-highest). "
            "Quality: few short tests, checked by a program; they show evident limits, not which model is better."
        )
        return "\n".join(
            [
                "### Models compared with Kryptos Core",
                "",
                f"{gpu} · RAM {hardware['ram_gb']} GB · {versions}",
                "",
                *table,
                "",
                note,
            ]
        )


def _cell(summary: dict[str, Any] | None, unit: str) -> str:
    return f"{summary['median']:g} {unit} ({summary['min']:g}-{summary['max']:g})" if summary else "-"
