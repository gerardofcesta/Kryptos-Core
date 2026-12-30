"""Overnight Batch Job Runner with max_safe_ctx chunking, checkpoints, exports & Thermal/RAM Watchdog."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import datetime
import io
import json
import math
import pathlib
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import SETTINGS
from ..engine.coordinator import describe_backend_error, get_gateway_coordinator
from ..paths import resolve_app_paths
from ..prompt_firewall import is_prompt_firewall_enabled, redact_messages
from .local_answer import without_reasoning
from .telemetry import get_gpu_telemetry, get_ram_telemetry
from .tuning_bounds import compute_tuning_bounds

BATCH_TASK_TYPES: tuple[str, ...] = (
    "translate_paragraphs",
    "bulk_summarize",
    "code_docstring_audit",
    "jsonl_extract",
)

ACTIVE_JOB_STATUSES = frozenset({"queued", "running", "paused", "paused_watchdog"})
TERMINAL_JOB_STATUSES = frozenset({"completed", "completed_with_errors", "cancelled", "failed"})
# This many failures in a row mean that the engine is down, not that a chunk is bad.
_MAX_CONSECUTIVE_FAILURES = 5
# A chunk that was running this many times when the program closed is probably what closed it.
_MAX_INTERRUPTIONS = 3
_SAVED_CONTENTS = ("input text", "model answers", "extra instructions", "model name", "job progress")


_JOB_ID_RE = re.compile(r"batch_[0-9a-f]{10}")


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def compute_safe_chunk_chars(model_alias: str = "local-fast", requested_chars: int | None = None) -> dict[str, int]:
    """Compute safe character budget per chunk strictly bounded by Layer 1 `max_safe_ctx`."""
    bounds = compute_tuning_bounds()
    is_heavy = (model_alias or "").strip().lower() in ("local-heavy", "heavy", "heavy-moe")
    tier_bounds = bounds["heavy_ctx"] if is_heavy else bounds["fast_ctx"]
    max_safe_ctx = int(tier_bounds.get("max_safe") or 8192)
    # Reserve ~60% of context for system instructions + model output; ~3.5 chars/token -> 1.4 * ctx chars
    max_chunk_chars = max(600, int(max_safe_ctx * 1.4))
    recommended_chars = max(600, min(max_chunk_chars, int(int(tier_bounds.get("recommended") or max_safe_ctx) * 1.0)))
    effective = recommended_chars
    if requested_chars is not None and requested_chars > 0:
        effective = max(200, min(max_chunk_chars, int(requested_chars)))
    return {
        "max_safe_ctx": max_safe_ctx,
        "max_chunk_chars": max_chunk_chars,
        "effective_chunk_chars": effective,
    }


def split_text_into_chunks(text: str, max_chunk_chars: int) -> list[str]:
    """Split text into chunks of at most `max_chunk_chars`: by paragraph, then line, then word.

    Spaces inside a chunk are never touched, because in code the indentation carries meaning.
    """
    cap = max(200, int(max_chunk_chars))
    text = (text or "").replace("\r\n", "\n").strip("\n")
    if not text.strip():
        return []
    if len(text) <= cap:
        return [text]
    separator = next((sep for sep in ("\n\n", "\n", " ") if sep in text), None)
    if separator is None:
        return [text[start : start + cap] for start in range(0, len(text), cap)]

    chunks: list[str] = []
    group: list[str] = []
    group_len = 0

    def _flush() -> None:
        nonlocal group_len
        joined = separator.join(group)
        if joined.strip():
            chunks.append(joined)
        group.clear()
        group_len = 0

    for piece in text.split(separator):
        if len(piece) > cap:
            _flush()
            chunks.extend(split_text_into_chunks(piece, cap))
            continue
        added = len(piece) + (len(separator) if group else 0)
        if group_len + added > cap:
            _flush()
            added = len(piece)
        group.append(piece)
        group_len += added
    _flush()
    return chunks


def _build_chunk_messages(
    task_type: str,
    chunk_text: str,
    *,
    target_language: str = "Italian",
    instruction: str = "",
    chunk_index: int = 0,
    total_chunks: int = 1,
) -> list[dict[str, str]]:
    extra = f" Extra instructions: {instruction.strip()}" if instruction.strip() else ""
    if task_type == "translate_paragraphs":
        sys_msg = (
            f"You are an accurate offline translator. Translate the provided text into {target_language}. "
            "Preserve structure, markdown, and technical terms. Output only the translation." + extra
        )
    elif task_type == "bulk_summarize":
        sys_msg = (
            "You are a concise analyst. Summarize the key facts, decisions, and entities in this text chunk "
            "using clear bullet points." + extra
        )
    elif task_type == "code_docstring_audit":
        sys_msg = (
            "You are a senior code reviewer. Audit this code snippet for missing docstrings, edge-case bugs, "
            "and security issues, and propose concise docstring/fix recommendations." + extra
        )
    else:  # jsonl_extract
        sys_msg = (
            "Extract structured entities, topics, and action items from this chunk as a single valid JSON object "
            "(or JSONL lines) with keys: entities, summary, tags." + extra
        )

    return [
        {"role": "system", "content": sys_msg},
        {
            "role": "user",
            "content": f"[Chunk {chunk_index + 1}/{total_chunks}]\n\n{chunk_text}",
        },
    ]


_COOLDOWN_MARGIN_C = 8.0
_RAM_RESUME_FACTOR = 1.25
_WATCHDOG_NUMBERS = frozenset(
    {"max_gpu_temp_c", "cooldown_gpu_temp_c", "min_free_ram_gb", "resume_free_ram_gb", "poll_interval_sec"}
)


@dataclass
class WatchdogConfig:
    """Thermal & anti-swap RAM Watchdog thresholds; a RAM floor of `None` follows the size of the computer."""

    enabled: bool = True
    max_gpu_temp_c: float = 82.0
    cooldown_gpu_temp_c: float = 74.0
    min_free_ram_gb: float | None = None
    resume_free_ram_gb: float | None = None
    poll_interval_sec: float = 1.5

    def ram_limits(self, total_ram_gb: float | None) -> tuple[float, float]:
        """Return `(pause below, resume above)`: 20% of the RAM, between 1.5 and 6 GiB, unless set by hand."""
        floor = self.min_free_ram_gb
        if floor is None:
            floor = round(max(1.5, min(6.0, 0.20 * (total_ram_gb or 0.0))), 2)
        resume = self.resume_free_ram_gb
        if resume is None or resume < floor:
            resume = round(floor * _RAM_RESUME_FACTOR, 2)
        return floor, resume

    def to_dict(self, total_ram_gb: float | None = None) -> dict[str, Any]:
        floor, resume = self.ram_limits(total_ram_gb)
        return {
            "enabled": self.enabled,
            "max_gpu_temp_c": self.max_gpu_temp_c,
            "cooldown_gpu_temp_c": self.cooldown_gpu_temp_c,
            "min_free_ram_gb": floor,
            "resume_free_ram_gb": resume,
            "poll_interval_sec": self.poll_interval_sec,
        }


class ThermalRamWatchdog:
    """Monitors GPU temperature & physical free RAM to auto-pause and auto-resume batch jobs."""

    def __init__(
        self,
        config: WatchdogConfig | None = None,
        telemetry_fn: Callable[[], tuple[dict[str, Any], dict[str, Any]]] | None = None,
    ) -> None:
        self.config = config or WatchdogConfig()
        self._telemetry_fn = telemetry_fn or (lambda: (get_gpu_telemetry(), get_ram_telemetry()))

    def evaluate(self) -> tuple[bool, bool, str | None, dict[str, Any]]:
        """
        Evaluate live GPU/RAM telemetry against watchdog thresholds.

        Returns `(should_pause, can_resume, reason, snapshot)`. A sensor that cannot be read does not
        stop the job: the snapshot lists it, so that the page can warn that nobody is watching it.
        """
        gpu, ram = self._telemetry_fn()
        raw_temp = gpu.get("tempC") if "tempC" in gpu else gpu.get("temperatureC")
        gpu_temp = float(raw_temp) if raw_temp is not None else None
        total_ram = float(ram.get("totalGb") or 0.0) or None
        # The RAM probe answers 0.0 for everything when it fails.
        free_ram = float(ram.get("freeGb") or 0.0) if (ram.get("freeGb") or total_ram) else None
        ram_floor, ram_resume = self.config.ram_limits(total_ram)

        reasons: list[str] = []
        can_resume = True
        if self.config.enabled:
            if gpu_temp is not None:
                if gpu_temp >= self.config.max_gpu_temp_c:
                    reasons.append(
                        f"GPU temperature {gpu_temp:.1f}°C >= threshold {self.config.max_gpu_temp_c:.1f}°C"
                    )
                can_resume = gpu_temp <= self.config.cooldown_gpu_temp_c
            if free_ram is not None:
                if free_ram < ram_floor:
                    reasons.append(f"Free RAM {free_ram:.2f} GiB < floor {ram_floor:.2f} GiB")
                can_resume = can_resume and free_ram >= ram_resume

        should_pause = bool(reasons)
        reason_str = "; ".join(reasons) or None
        unknown = [name for name, value in (("gpu_temperature", gpu_temp), ("free_ram", free_ram)) if value is None]
        return should_pause, can_resume, reason_str, {
            "triggered": should_pause,
            "can_resume": can_resume,
            "reason": reason_str,
            "gpu_temp_c": gpu_temp,
            "free_ram_gb": free_ram,
            "unknown_sensors": unknown,
            "checked_at": _utc_now_iso(),
            "thresholds": self.config.to_dict(total_ram),
        }


@dataclass
class BatchChunk:
    """Single checkpointed work unit inside a BatchJob."""

    index: int
    input_text: str
    status: str = "pending"  # "pending" | "running" | "done" | "error" | "cancelled"
    output_text: str = ""
    duration_ms: int = 0
    error: str | None = None
    updated_at: str | None = None
    attempts: int = 0

    def to_dict(self, include_text: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "index": self.index,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "updated_at": self.updated_at,
            "attempts": self.attempts,
            "input_chars": len(self.input_text),
            "output_chars": len(self.output_text),
        }
        if include_text:
            out["input_text"] = self.input_text
            out["output_text"] = self.output_text
        return out


@dataclass
class BatchJob:
    """Resumable chunked overnight batch job."""

    job_id: str
    task_type: str
    model: str
    max_safe_ctx: int
    chunk_chars: int
    target_language: str = "Italian"
    instruction: str = ""
    persist_checkpoint: bool = False
    status: str = "queued"  # "queued" | "running" | "paused" | "paused_watchdog" | one of TERMINAL_JOB_STATUSES
    created_at: str = field(default_factory=_utc_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    watchdog_pause_count: int = 0
    watchdog_reason: str | None = None
    error: str | None = None
    checkpoint_error: str | None = None
    chunks: list[BatchChunk] = field(default_factory=list)

    def completed_count(self) -> int:
        return sum(1 for c in self.chunks if c.status == "done")

    def eta_seconds(self) -> float | None:
        done_chunks = [c for c in self.chunks if c.status == "done" and c.duration_ms > 0]
        remaining = sum(1 for c in self.chunks if c.status in ("pending", "running"))
        if not done_chunks or remaining == 0:
            return 0.0 if remaining == 0 else None
        avg_ms = sum(c.duration_ms for c in done_chunks) / len(done_chunks)
        return round((avg_ms * remaining) / 1000.0, 1)

    def to_dict(self, include_chunks: bool = True) -> dict[str, Any]:
        total = len(self.chunks)
        done = self.completed_count()
        pct = round((done / total) * 100.0, 1) if total > 0 else 0.0
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "task_type": self.task_type,
            "model": self.model,
            "max_safe_ctx": self.max_safe_ctx,
            "chunk_chars": self.chunk_chars,
            "target_language": self.target_language,
            "instruction": self.instruction,
            "persist_checkpoint": self.persist_checkpoint,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total_chunks": total,
            "completed_chunks": done,
            "failed_chunks": sum(1 for c in self.chunks if c.status == "error"),
            "progress_pct": pct,
            "eta_seconds": self.eta_seconds(),
            "watchdog_pause_count": self.watchdog_pause_count,
            "watchdog_reason": self.watchdog_reason,
            "error": self.error,
            "checkpoint_error": self.checkpoint_error,
        }
        if include_chunks:
            payload["chunks"] = [c.to_dict(include_text=True) for c in self.chunks]
        return payload


def _job_from_checkpoint(data: dict[str, Any]) -> BatchJob:
    """Rebuild a saved job; raises `KeyError`, `TypeError` or `ValueError` when the file is not one of ours."""
    job_id = str(data["job_id"])
    if not _JOB_ID_RE.fullmatch(job_id) or data["task_type"] not in BATCH_TASK_TYPES:
        raise ValueError("not a batch checkpoint")
    chunks = [
        BatchChunk(
            index=index,
            input_text=str(raw["input_text"]),
            status=str(raw["status"]),
            output_text=str(raw.get("output_text") or ""),
            duration_ms=int(raw.get("duration_ms") or 0),
            error=raw.get("error"),
            updated_at=raw.get("updated_at"),
            attempts=int(raw.get("attempts") or 0),
        )
        for index, raw in enumerate(data["chunks"])
    ]
    for chunk in chunks:
        if chunk.status != "running":
            continue
        if chunk.attempts >= _MAX_INTERRUPTIONS:
            chunk.status = "error"
            chunk.error = f"The program closed {chunk.attempts} times while working on this chunk."
        else:
            chunk.status = "pending"
    return BatchJob(
        job_id=job_id,
        task_type=str(data["task_type"]),
        model=str(data["model"]),
        max_safe_ctx=int(data["max_safe_ctx"]),
        chunk_chars=int(data["chunk_chars"]),
        target_language=str(data.get("target_language") or "Italian"),
        instruction=str(data.get("instruction") or ""),
        persist_checkpoint=True,
        status=str(data["status"]),
        created_at=str(data["created_at"]),
        started_at=data.get("started_at"),
        finished_at=data.get("finished_at"),
        watchdog_pause_count=int(data.get("watchdog_pause_count") or 0),
        error=data.get("error"),
        chunks=chunks,
    )


LlmChunkCallable = Callable[[str, list[dict[str, str]], int], Awaitable[str]]


async def _default_llm_chunk_call(model: str, messages: list[dict[str, str]], num_ctx: int) -> str:
    coord = get_gateway_coordinator()
    spec = await coord.locate_model(coord.resolve_model(model or "local-fast"))
    backend = coord.get_backend(spec.backend_name)
    if is_prompt_firewall_enabled():
        messages, _ = redact_messages(messages)
    payload: dict[str, Any] = {
        "model": spec.concrete_model,
        "messages": messages,
        "temperature": 0.2,
        "stream": False,
    }
    if spec.backend_name == "ollama":
        payload["options"] = {"num_ctx": int(num_ctx)}
    status, resp = await backend.chat_completions(payload, timeout=180.0)
    if status >= 400 or not isinstance(resp, dict):
        raise RuntimeError(f"Kryptos Core backend error ({status}): {describe_backend_error(spec, status, resp)}")
    choices = resp.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        if isinstance(msg, dict) and msg.get("content"):
            return without_reasoning(str(msg["content"]))
    if resp.get("message") and isinstance(resp["message"], dict):
        return str(resp["message"].get("content") or "").strip()
    return ""


class BatchJobRunner:
    """Async chunked batch queue manager with checkpoints, pause/resume/cancel & Thermal/RAM Watchdog."""

    def __init__(
        self,
        *,
        checkpoint_dir: pathlib.Path | None = None,
        watchdog: ThermalRamWatchdog | None = None,
        llm_fn: LlmChunkCallable | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, BatchJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._interrupted: set[str] = set()
        self._checkpoint_dir = checkpoint_dir or (
            resolve_app_paths("KryptosCore", env_prefix="KRYPTOS", ephemeral_cache=True).data_dir / "batch"
        )
        self.watchdog = watchdog or ThermalRamWatchdog()
        self._llm_fn = llm_fn or _default_llm_chunk_call
        self._load_checkpoints()

    def set_llm_fn(self, fn: LlmChunkCallable) -> None:
        """Override LLM chunk executor (useful for deterministic unit tests)."""
        self._llm_fn = fn

    def _save_checkpoint(self, job: BatchJob) -> None:
        if not job.persist_checkpoint:
            return
        dest = self._checkpoint_dir / f"{job.job_id}.json"
        tmp = self._checkpoint_dir / f".{job.job_id}.{secrets.token_hex(4)}.tmp"
        try:
            self._checkpoint_dir.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(job.to_dict(include_chunks=True), indent=2, ensure_ascii=True), encoding="utf-8")
            tmp.replace(dest)
            job.checkpoint_error = None
        except OSError as exc:
            # A full disk must not cost the results already in memory.
            job.checkpoint_error = f"Progress not saved: {exc.strerror or exc}"
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    def _load_checkpoints(self) -> None:
        """Bring back saved jobs as paused; those that were at work wait for `resume_interrupted_jobs`."""
        jobs: list[BatchJob] = []
        for path in self._checkpoint_dir.glob("batch_*.json"):
            try:
                jobs.append(_job_from_checkpoint(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, KeyError, TypeError, ValueError, AttributeError):
                continue
        for job in sorted(jobs, key=lambda item: item.created_at):
            if job.status in ACTIVE_JOB_STATUSES:
                if job.status != "paused":
                    self._interrupted.add(job.job_id)
                job.status = "paused"
            self._jobs[job.job_id] = job

    async def resume_interrupted_jobs(self) -> list[str]:
        """Continue the saved jobs that were at work when the program closed."""
        resumed = [job_id for job_id in sorted(self._interrupted) if job_id in self._jobs]
        self._interrupted.clear()
        for job_id in resumed:
            await self.resume_job(job_id)
        return resumed

    def _collect_input_chunks(self, payload: dict[str, Any], chunk_chars: int) -> list[str]:
        raw_items = payload.get("items")
        if isinstance(raw_items, list) and raw_items:
            out: list[str] = []
            for item in raw_items:
                out.extend(split_text_into_chunks(str(item or ""), chunk_chars))
            return out
        return split_text_into_chunks(str(payload.get("input_text") or ""), chunk_chars)

    async def create_and_start_job(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        task_type = str(payload.get("task_type") or "bulk_summarize").strip()
        if task_type not in BATCH_TASK_TYPES:
            return 400, {"ok": False, "error": f"Invalid task_type '{task_type}'. Must be one of {BATCH_TASK_TYPES}."}

        for name in ("persist_checkpoint", "auto_start"):
            if not isinstance(payload.get(name, False), bool):
                return 422, {"ok": False, "error": f"'{name}' must be true or false, without quotes."}
        persist = payload.get("persist_checkpoint", False)
        auto_start = payload.get("auto_start", True)

        model = str(payload.get("model") or SETTINGS.fast_model or "local-fast").strip()
        req_chunk_chars = payload.get("chunk_chars")
        try:
            req_chars_int = int(req_chunk_chars) if req_chunk_chars is not None else None
        except (TypeError, ValueError):
            req_chars_int = None

        sizing = compute_safe_chunk_chars(model, req_chars_int)
        chunk_texts = self._collect_input_chunks(payload, sizing["effective_chunk_chars"])
        if not chunk_texts:
            return 400, {"ok": False, "error": "Provide non-empty 'input_text' or 'items' to process."}

        job_id = f"batch_{secrets.token_hex(5)}"
        chunks = [BatchChunk(index=idx, input_text=txt) for idx, txt in enumerate(chunk_texts)]
        job = BatchJob(
            job_id=job_id,
            task_type=task_type,
            model=model,
            max_safe_ctx=sizing["max_safe_ctx"],
            chunk_chars=sizing["effective_chunk_chars"],
            target_language=str(payload.get("target_language") or "Italian").strip() or "Italian",
            instruction=str(payload.get("instruction") or "").strip(),
            persist_checkpoint=persist,
            status="running" if auto_start else "paused",
            started_at=_utc_now_iso() if auto_start else None,
            chunks=chunks,
        )

        with self._lock:
            self._jobs[job_id] = job
            self._save_checkpoint(job)

        if auto_start:
            task = asyncio.create_task(self._run_job_loop(job_id))
            with self._lock:
                self._tasks[job_id] = task

        return 200, {
            "ok": True,
            "job": job.to_dict(include_chunks=True),
            "storage": {
                "saved_to_disk": persist,
                "folder": str(self._checkpoint_dir) if persist else None,
                "contents": list(_SAVED_CONTENTS) if persist else [],
            },
        }

    async def _run_job_loop(self, job_id: str) -> None:
        consecutive_failures = 0
        while True:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None or job.status in TERMINAL_JOB_STATUSES:
                    return
                status_now = job.status
                work_left = any(ch.status == "pending" for ch in job.chunks)

            if status_now == "paused":
                await asyncio.sleep(0.05)
                continue

            # Evaluate Thermal & RAM Watchdog before processing next chunk
            # (a job with nothing left to do does not wait for memory to be marked as finished)
            should_pause, can_resume, reason, _ = self.watchdog.evaluate() if work_left else (False, True, None, None)
            if status_now == "paused_watchdog":
                if can_resume and not should_pause:
                    with self._lock:
                        if job.status == "paused_watchdog":
                            job.status = "running"
                            job.watchdog_reason = None
                            self._save_checkpoint(job)
                else:
                    await asyncio.sleep(max(0.02, self.watchdog.config.poll_interval_sec))
                    continue
            elif should_pause:
                with self._lock:
                    if job.status == "running":
                        job.status = "paused_watchdog"
                        job.watchdog_pause_count += 1
                        job.watchdog_reason = reason
                        self._save_checkpoint(job)
                await asyncio.sleep(max(0.02, self.watchdog.config.poll_interval_sec))
                continue

            # Find next pending chunk
            next_chunk: BatchChunk | None = None
            with self._lock:
                for ch in job.chunks:
                    if ch.status == "pending":
                        ch.status = "running"
                        ch.attempts += 1
                        next_chunk = ch
                        break
                if next_chunk is None:
                    failed = sum(1 for ch in job.chunks if ch.status == "error")
                    job.status = "completed_with_errors" if failed else "completed"
                    job.error = f"{failed} of {len(job.chunks)} chunks failed." if failed else None
                    job.finished_at = _utc_now_iso()
                self._save_checkpoint(job)
                if next_chunk is None:
                    return

            t0 = time.monotonic()
            try:
                msgs = _build_chunk_messages(
                    job.task_type,
                    next_chunk.input_text,
                    target_language=job.target_language,
                    instruction=job.instruction,
                    chunk_index=next_chunk.index,
                    total_chunks=len(job.chunks),
                )
                out_text = await self._llm_fn(job.model, msgs, job.max_safe_ctx)
                elapsed_ms = max(1, int(round((time.monotonic() - t0) * 1000.0)))
                with self._lock:
                    if job.status == "cancelled":
                        next_chunk.status = "cancelled"
                    else:
                        next_chunk.status = "done"
                        next_chunk.output_text = out_text
                        next_chunk.duration_ms = elapsed_ms
                        next_chunk.updated_at = _utc_now_iso()
                        consecutive_failures = 0
                    self._save_checkpoint(job)
            except asyncio.CancelledError:
                with self._lock:
                    if next_chunk.status == "running":
                        next_chunk.status = "pending"
                        next_chunk.attempts -= 1
                    self._save_checkpoint(job)
                raise
            except Exception as exc:
                elapsed_ms = max(1, int(round((time.monotonic() - t0) * 1000.0)))
                with self._lock:
                    next_chunk.status = "error"
                    # Timeouts have an empty message.
                    next_chunk.error = str(exc) or type(exc).__name__
                    next_chunk.duration_ms = elapsed_ms
                    next_chunk.updated_at = _utc_now_iso()
                    consecutive_failures += 1
                    if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES and job.status != "cancelled":
                        job.status = "failed"
                        job.error = f"Stopped after {consecutive_failures} failures in a row: {next_chunk.error}"
                        job.finished_at = _utc_now_iso()
                    self._save_checkpoint(job)

    def list_jobs(self) -> dict[str, Any]:
        _, _, _, wd_snap = self.watchdog.evaluate()
        with self._lock:
            jobs = [j.to_dict(include_chunks=False) for j in reversed(list(self._jobs.values()))]
        return {
            "ok": True,
            "jobs": jobs,
            "watchdog": wd_snap,
        }

    def get_job(self, job_id: str) -> tuple[int, dict[str, Any]]:
        _, _, _, wd_snap = self.watchdog.evaluate()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"Batch job '{job_id}' not found."}
            return 200, {"ok": True, "job": job.to_dict(include_chunks=True), "watchdog": wd_snap}

    def pause_job(self, job_id: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"Batch job '{job_id}' not found."}
            if job.status in TERMINAL_JOB_STATUSES:
                return 409, {"ok": False, "error": f"Cannot pause job in terminal state '{job.status}'."}
            job.status = "paused"
            self._save_checkpoint(job)
            return 200, {"ok": True, "job": job.to_dict(include_chunks=False)}

    async def resume_job(self, job_id: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"Batch job '{job_id}' not found."}
            if job.status in ("completed", "cancelled"):
                return 409, {"ok": False, "error": f"Cannot resume job in state '{job.status}'."}
            for ch in job.chunks:
                if ch.status == "error":
                    ch.status = "pending"
                    ch.error = None
                    ch.attempts = 0
            self._interrupted.discard(job_id)
            job.error = None
            job.finished_at = None
            job.started_at = job.started_at or _utc_now_iso()
            job.status = "running"
            job.watchdog_reason = None
            self._save_checkpoint(job)
            task = self._tasks.get(job_id)
            need_spawn = task is None or task.done()
            if need_spawn:
                self._tasks[job_id] = asyncio.create_task(self._run_job_loop(job_id))
            return 200, {"ok": True, "job": job.to_dict(include_chunks=False)}

    def cancel_job(self, job_id: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"Batch job '{job_id}' not found."}
            if job.status in TERMINAL_JOB_STATUSES:
                return 409, {"ok": False, "error": f"Cannot cancel job in terminal state '{job.status}'."}
            job.status = "cancelled"
            job.finished_at = _utc_now_iso()
            for ch in job.chunks:
                if ch.status in ("pending", "running"):
                    ch.status = "cancelled"
            self._save_checkpoint(job)
            task = self._tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
            return 200, {"ok": True, "job": job.to_dict(include_chunks=False)}

    def delete_job(self, job_id: str) -> tuple[int, dict[str, Any]]:
        """Forget a job and remove its saved file, texts included."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"Batch job '{job_id}' not found."}
            if job.status in ACTIVE_JOB_STATUSES - {"paused"}:
                return 409, {"ok": False, "error": f"Cancel the job before deleting it (state '{job.status}')."}
            try:
                (self._checkpoint_dir / f"{job_id}.json").unlink(missing_ok=True)
            except OSError as exc:
                return 500, {"ok": False, "error": f"Saved file not deleted: {exc.strerror or exc}"}
            del self._jobs[job_id]
            self._interrupted.discard(job_id)
            self._tasks.pop(job_id, None)
            return 200, {"ok": True, "deleted": job_id}

    def export_job(self, job_id: str, fmt: str = "md") -> tuple[int, str | dict[str, Any], str, str]:
        """Export job results as Markdown, JSON, or CSV."""
        norm_fmt = (fmt or "md").strip().lower()
        if norm_fmt not in ("md", "markdown", "json", "csv"):
            return 400, {"ok": False, "error": "Unsupported export format (use md, json, csv)."}, "application/json", ""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return 404, {"ok": False, "error": f"Batch job '{job_id}' not found."}, "application/json", ""
            job_dict = job.to_dict(include_chunks=True)

        if norm_fmt == "json":
            return (
                200,
                json.dumps(job_dict, indent=2, ensure_ascii=False),
                "application/json; charset=utf-8",
                f"{job_id}.json",
            )
        if norm_fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["index", "status", "duration_ms", "input_text", "output_text", "error"])
            for ch in job_dict["chunks"]:
                writer.writerow([
                    ch["index"],
                    ch["status"],
                    ch["duration_ms"],
                    ch["input_text"],
                    ch["output_text"],
                    ch.get("error") or "",
                ])
            return (
                200,
                buf.getvalue(),
                "text/csv; charset=utf-8",
                f"{job_id}.csv",
            )

        # Markdown
        lines = [
            f"# Kryptos Core Batch Export — {job_id}",
            "",
            f"- **Task:** `{job_dict['task_type']}`",
            f"- **Model:** `{job_dict['model']}` (`max_safe_ctx={job_dict['max_safe_ctx']}`)",
            f"- **Status:** `{job_dict['status']}` ({job_dict['completed_chunks']}/{job_dict['total_chunks']} chunks)",
            "",
        ]
        for ch in job_dict["chunks"]:
            lines.append(f"## Chunk {ch['index'] + 1} [{ch['status']}]")
            lines.append("")
            lines.append(ch["output_text"] or ch.get("error") or "_(no output)_")
            lines.append("")
        return (
            200,
            "\n".join(lines),
            "text/markdown; charset=utf-8",
            f"{job_id}.md",
        )

    def get_watchdog_status(self) -> dict[str, Any]:
        _, _, _, snap = self.watchdog.evaluate()
        return {"ok": True, "watchdog": snap}

    def update_watchdog_config(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if not isinstance(payload.get("enabled", True), bool):
            return 422, {"ok": False, "error": "'enabled' must be true or false, without quotes."}
        values: dict[str, float] = {}
        for name in _WATCHDOG_NUMBERS & payload.keys():
            raw = payload[name]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
                return 422, {"ok": False, "error": f"'{name}' must be a number."}
            values[name] = float(raw)

        with self._lock:
            cfg = self.watchdog.config
            cfg.enabled = payload.get("enabled", cfg.enabled)
            if "max_gpu_temp_c" in values:
                cfg.max_gpu_temp_c = max(50.0, min(98.0, values["max_gpu_temp_c"]))
                cfg.cooldown_gpu_temp_c = min(cfg.cooldown_gpu_temp_c, cfg.max_gpu_temp_c - _COOLDOWN_MARGIN_C)
            if "cooldown_gpu_temp_c" in values:
                cfg.cooldown_gpu_temp_c = max(40.0, min(cfg.max_gpu_temp_c - 1.0, values["cooldown_gpu_temp_c"]))
            if "min_free_ram_gb" in values:
                cfg.min_free_ram_gb = max(1.0, min(128.0, values["min_free_ram_gb"]))
            if "resume_free_ram_gb" in values:
                cfg.resume_free_ram_gb = min(128.0, values["resume_free_ram_gb"])
            if "poll_interval_sec" in values:
                cfg.poll_interval_sec = max(0.02, min(30.0, values["poll_interval_sec"]))
        return 200, self.get_watchdog_status()


_BATCH_RUNNER: BatchJobRunner | None = None
_BATCH_LOCK = threading.Lock()


def get_batch_runner() -> BatchJobRunner:
    """Return singleton BatchJobRunner instance."""
    global _BATCH_RUNNER
    with _BATCH_LOCK:
        if _BATCH_RUNNER is None:
            _BATCH_RUNNER = BatchJobRunner()
        return _BATCH_RUNNER
