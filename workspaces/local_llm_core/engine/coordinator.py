"""Unified EngineCoordinator & Tier Switcher integration for Kryptos Core Gateway."""

from __future__ import annotations

import asyncio
import contextlib
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

from ..cloud_guard import is_cloud_name
from ..config import (
    SEARCH_ONLY_NAMES,
    ALLOWED_ENGINE_ACTIONS,
    HEAVY_HOST,
    HEAVY_PORT,
    MODEL_NAME_RE,
    OLLAMA_HOST,
    OLLAMA_PORT,
    PROJECT_ROOT,
    SCRIPTS_DIR,
    SETTINGS,
)
from ..services.telemetry import (
    _http_json,
    get_ram_telemetry,
    invalidate_telemetry_cache,
    read_active_heavy_model,
)
from .backends.colibri import ColibriBackend
from .backends.llamacpp import LlamaCppBackend
from .backends.lmstudio import LmStudioBackend
from .backends.ollama import OllamaBackend
from .tier_switcher import TierSwitcher, get_engine_coordinator


def _resolve_pwsh() -> str | None:
    found = shutil.which("pwsh")
    if found:
        return found
    default_pwsh = pathlib.Path(r"C:\Program Files\PowerShell\7\pwsh.exe")
    if default_pwsh.is_file():
        return str(default_pwsh)
    return shutil.which("powershell")


def _clamp_int(value: Any, default: int, min_val: int, max_val: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(min_val, min(max_val, num))


def _subprocess_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


@contextlib.contextmanager
def acquire_engine_lock(timeout: float = 120.0) -> Iterator[None]:
    """Acquire the process/thread-unified EngineCoordinator lock."""
    with get_engine_coordinator().acquire(timeout=timeout):
        yield


class GatewayEngineError(RuntimeError):
    """Structured HTTP-mappable error raised by `GatewayEngineCoordinator`."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        error_type: str = "engine_error",
        code: str = "engine_error",
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type
        self.code = code
        self.retry_after = retry_after


@dataclass(frozen=True)
class ResolvedModelSpec:
    """Resolved target backend and concrete model for a requested model/alias."""

    requested_model: str
    alias: str
    tier: str
    backend_name: str
    concrete_model: str


_STATUS_TTL_SEC = 3.0
_LOCATION_TTL_SEC = 30.0

_ALIAS_ENV_VARS = {"auto": "LOCAL_FAST_MODEL", "local-fast": "LOCAL_FAST_MODEL", "local-balanced": "LOCAL_BALANCED_MODEL"}


def describe_backend_error(spec: ResolvedModelSpec, status: int, data: Any) -> str:
    """Return the backend error text; for a missing default model, also say how to choose an installed one."""
    err = data.get("error") if isinstance(data, dict) else None
    message = str(err.get("message") or "") if isinstance(err, dict) else str(err or "")
    message = message or f"HTTP {status}"
    env_var = _ALIAS_ENV_VARS.get(spec.alias)
    if status == 404 and env_var:
        message += (
            f". '{spec.alias}' points to the model '{spec.concrete_model}', which is not installed. "
            f"Set {env_var} in .env to an installed model (`ollama list`, or the list in LM Studio) and "
            "restart the gateway, or request that model by name."
        )
    return message


def _is_listed(wanted: str, models: list[str]) -> bool:
    return wanted in models or f"{wanted}:latest" in models


def can_answer(name: str) -> bool:
    return not any(part in name.lower() for part in SEARCH_ONLY_NAMES)


class GatewayEngineCoordinator:
    """
    Unified coordinator managing exclusive Fast/Heavy tier execution,
    OpenAI alias resolution, anti-swap guards, and lifecycle control actions.
    """

    def __init__(self) -> None:
        self.ollama = OllamaBackend()
        self.colibri = ColibriBackend()
        self.llamacpp = LlamaCppBackend()
        self.lmstudio = LmStudioBackend()
        self._loop_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._seen_tier: tuple[float, str] | None = None
        self._located: dict[str, tuple[float, str]] = {}
        self._tuning_lock = threading.Lock()
        self._fast_num_ctx: int = self._initial_fast_num_ctx()
        self._heavy_ram_limit_gb: int | None = None
        self._heavy_ctx: int | None = None

    @staticmethod
    def _initial_fast_num_ctx() -> int:
        for env_key in ("LOCAL_FAST_NUM_CTX", "OLLAMA_CONTEXT_LENGTH", "OLLAMA_NUM_CTX"):
            raw = os.environ.get(env_key, "").strip()
            if raw:
                return _clamp_int(raw, 16384, 1024, 131072)
        return 16384

    def get_fast_num_ctx(self) -> int:
        """Return the active Fast-tier (Ollama) `num_ctx` setting."""
        with self._tuning_lock:
            return self._fast_num_ctx

    def context_options(self, backend_name: str) -> dict[str, Any]:
        """Return what to add to a request so that Ollama loads the model with the chosen context."""
        return {"options": {"num_ctx": self.get_fast_num_ctx()}} if backend_name == "ollama" else {}

    def set_fast_num_ctx(self, num_ctx: int) -> int:
        """Remember the context length of Ollama until the program closes."""
        clamped = _clamp_int(num_ctx, 16384, 1024, 131072)
        with self._tuning_lock:
            self._fast_num_ctx = clamped
        return clamped

    def set_heavy_tuning(self, *, ram_limit_gb: int | None = None, ctx: int | None = None) -> None:
        """Record the latest Heavy MoE RAM limit and context length."""
        with self._tuning_lock:
            if ram_limit_gb is not None:
                self._heavy_ram_limit_gb = _clamp_int(ram_limit_gb, 12, 4, 256)
            if ctx is not None:
                self._heavy_ctx = _clamp_int(ctx, 16384, 1024, 131072)

    def get_tuning_state(self) -> dict[str, int | None]:
        """Return the current settings of the two engines."""
        with self._tuning_lock:
            return {
                "fast_num_ctx": self._fast_num_ctx,
                "heavy_ram_limit_gb": self._heavy_ram_limit_gb,
                "heavy_ctx": self._heavy_ctx,
            }

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._loop_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._loop_locks[loop] = lock
        return lock

    def get_heavy_model_id(self) -> str:
        meta = read_active_heavy_model()
        if meta:
            for key in ("modelId", "model", "name", "id"):
                val = meta.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        return os.environ.get("HEAVY_MOE_MODEL_ID", SETTINGS.heavy_model)

    def resolve_model(self, requested_model: str) -> ResolvedModelSpec:
        """Resolve canonical virtual alias (`auto`, `local-fast`, `local-balanced`, `local-heavy`) or concrete ID."""
        raw = (requested_model or "").strip()
        if not raw or not MODEL_NAME_RE.match(raw):
            raise GatewayEngineError(
                400,
                f"Invalid model identifier: {requested_model!r}",
                error_type="invalid_request_error",
                code="invalid_model",
            )

        lowered = raw.lower()
        if lowered == "auto":
            return ResolvedModelSpec(
                requested_model=raw,
                alias="auto",
                tier="fast",
                backend_name="ollama",
                concrete_model=os.environ.get("LOCAL_FAST_MODEL", SETTINGS.fast_model),
            )
        if lowered == "local-fast":
            return ResolvedModelSpec(
                requested_model=raw,
                alias="local-fast",
                tier="fast",
                backend_name="ollama",
                concrete_model=os.environ.get("LOCAL_FAST_MODEL", SETTINGS.fast_model),
            )
        if lowered == "local-balanced":
            return ResolvedModelSpec(
                requested_model=raw,
                alias="local-balanced",
                tier="fast",
                backend_name="ollama",
                concrete_model=os.environ.get("LOCAL_BALANCED_MODEL", SETTINGS.balanced_model),
            )
        if lowered == "local-heavy":
            return ResolvedModelSpec(
                requested_model=raw,
                alias="local-heavy",
                tier="heavy",
                backend_name="colibri",
                concrete_model=self.get_heavy_model_id(),
            )

        heavy_id = self.get_heavy_model_id()
        if raw == heavy_id or lowered in ("heavy", "heavy-moe", "colibri"):
            return ResolvedModelSpec(
                requested_model=raw,
                alias="local-heavy",
                tier="heavy",
                backend_name="colibri",
                concrete_model=heavy_id if lowered in ("heavy", "heavy-moe", "colibri") else raw,
            )

        return ResolvedModelSpec(
            requested_model=raw,
            alias=raw,
            tier="fast",
            backend_name="ollama",
            concrete_model=raw,
        )

    async def locate_model(self, spec: ResolvedModelSpec) -> ResolvedModelSpec:
        """
        Point a Fast-tier spec at the engine that lists its model: Ollama first, then LM Studio, then llama.cpp.

        A model nobody lists goes to the first open engine, which reports it as missing. Names of cloud models
        always go to Ollama, whose backend refuses them. While the user has not chosen the
        models of `auto`, `local-fast` and `local-balanced`, these names use the first installed model that can
        answer: Ollama lists the latest one first.
        """
        wanted = spec.concrete_model
        if spec.tier != "fast" or is_cloud_name(wanted):
            return spec
        seen_at, name = self._located.get(wanted, (0.0, ""))
        if name and time.monotonic() - seen_at < _LOCATION_TTL_SEC:
            return replace(spec, backend_name=name)

        engines = (self.ollama, self.lmstudio, self.llamacpp)
        listings = [await self.ollama.list_models()]
        if _is_listed(wanted, listings[0]):
            name = "ollama"
        else:
            listings += await asyncio.gather(*(backend.list_models() for backend in engines[1:]))
            name = next((b.name for b, models in zip(engines, listings, strict=True) if _is_listed(wanted, models)), "")
        if name:
            self._located[wanted] = (time.monotonic(), name)
            return replace(spec, backend_name=name)

        if spec.alias in _ALIAS_ENV_VARS and not any(os.environ.get(name) for name in _ALIAS_ENV_VARS.values()):
            for backend, models in zip(engines, listings, strict=True):
                if found := next((m for m in models if can_answer(m)), None):
                    return replace(spec, backend_name=backend.name, concrete_model=found)

        for backend in engines:
            if await backend.health():
                return replace(spec, backend_name=backend.name)
        return spec

    def get_backend(self, backend_name: str):
        mapping = {
            "ollama": self.ollama,
            "colibri": self.colibri,
            "llamacpp": self.llamacpp,
            "lmstudio": self.lmstudio,
        }
        return mapping.get(backend_name, self.ollama)

    async def get_active_tier(self) -> str:
        """Probe every engine concurrently; an active tier is remembered for a few seconds."""
        if self._seen_tier and time.monotonic() - self._seen_tier[0] < _STATUS_TTL_SEC:
            return self._seen_tier[1]
        heavy_ok, *fast = await asyncio.gather(
            self.colibri.health(), self.ollama.health(), self.lmstudio.health(), self.llamacpp.health()
        )
        if not (heavy_ok or any(fast)):
            return "none"
        tier = "heavy" if heavy_ok else "fast"
        self._seen_tier = (time.monotonic(), tier)
        return tier

    def forget_status(self) -> bool:
        """Drop remembered engine status, after an engine was started, stopped or failed. True if there was any."""
        had_status = self._seen_tier is not None
        self._seen_tier = None
        self._located.clear()
        return had_status

    async def confirm_active_tier(self, target_tier: str) -> str:
        """Return the active tier; a remembered one that is not `target_tier` is checked again first."""
        active = await self.get_active_tier()
        if active != target_tier and self.forget_status():
            active = await self.get_active_tier()
        return active

    def _switch_tier_sync(self, target_tier: str) -> tuple[bool, str]:
        switcher = TierSwitcher(
            project_root=PROJECT_ROOT,
            ollama_host=OLLAMA_HOST,
            ollama_port=OLLAMA_PORT,
            heavy_host=HEAVY_HOST,
            heavy_port=HEAVY_PORT,
        )
        return switcher.ensure_tier(
            target_tier=target_tier,
            retention_mode="ephemeral",
        )

    async def ensure_tier(
        self,
        target_tier: str,
        *,
        allow_tier_switch: bool = False,
    ) -> bool:
        """
        Ensure `target_tier` ('fast' or 'heavy') is active.
        Returns True if a cold-swap/tier switch was performed, False if already online.
        """
        active = await self.confirm_active_tier(target_tier)
        if active == target_tier:
            return False

        if not allow_tier_switch:
            if target_tier == "heavy" or active in ("fast", "heavy"):
                raise GatewayEngineError(
                    409,
                    (
                        f"Automatic tier switch from '{active}' to '{target_tier}' is disabled. "
                        "Pass header 'X-Allow-Tier-Switch: true' to authorize cold-swap."
                    ),
                    error_type="conflict_error",
                    code="tier_switch_not_allowed",
                )
            raise GatewayEngineError(
                503,
                (
                    f"Target tier '{target_tier}' is offline. Start it manually or pass "
                    "header 'X-Allow-Tier-Switch: true'."
                ),
                error_type="service_unavailable",
                code="backend_offline",
                retry_after=5,
            )

        if target_tier == "heavy":
            ram = get_ram_telemetry()
            free_gb = float(ram.get("freeGb") or 0.0)
            if free_gb > 0.0 and free_gb < 10.0:
                raise GatewayEngineError(
                    503,
                    f"Anti-swap guard: free RAM ({free_gb:.2f} GiB) below critical 10.0 GiB threshold.",
                    error_type="insufficient_resources",
                    code="anti_swap_guard",
                    retry_after=15,
                )

        async with self._get_async_lock():
            if await self.confirm_active_tier(target_tier) == target_tier:
                return False
            ok, msg = await asyncio.to_thread(self._switch_tier_sync, target_tier)
            self.forget_status()
            invalidate_telemetry_cache()
            if not ok:
                raise GatewayEngineError(
                    503,
                    f"Failed switching to tier '{target_tier}': {msg}",
                    error_type="service_unavailable",
                    code="tier_switch_failed",
                    retry_after=10,
                )
            return True


def execute_engine_action(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Execute explicit engine control action (`start_fast`, `start_heavy`, `stop_all`, `unload_vram`, `shutdown_app`)."""
    action = str(payload.get("action") or "").strip()
    if action not in ALLOWED_ENGINE_ACTIONS:
        return 400, {"ok": False, "error": f"Action not allowed: {action}"}

    for field in ("force", "restart"):
        if not isinstance(payload.get(field, False), bool):
            return 422, {"ok": False, "error": f"'{field}' must be true or false, without quotes."}

    try:
        with acquire_engine_lock():
            res = _execute_engine_action_locked(action, payload)
        get_gateway_coordinator().forget_status()
        invalidate_telemetry_cache()
        return res
    except TimeoutError as exc:
        return 409, {"ok": False, "error": f"Another engine command is still running: {exc}"}


def _close_this_program_soon() -> None:
    """Ask our own server to stop, once the answer to the page has left."""

    def interrupt() -> None:
        if sys.platform == "win32":
            signal.raise_signal(signal.SIGINT)
        else:
            os.kill(os.getpid(), signal.SIGINT)

    timer = threading.Timer(0.35, interrupt)
    timer.daemon = True
    timer.start()


def _should_use_python_runner(pwsh_exe: str | None, target_script: pathlib.Path) -> bool:
    return (
        sys.platform != "win32"
        or os.environ.get("LOCAL_LLM_USE_PYTHON_RUNNER") == "1"
        or not pwsh_exe
        or not target_script.is_file()
    )


def _execute_engine_action_locked(action: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if action == "unload_vram":
        ollama_exe = shutil.which("ollama")
        if not ollama_exe:
            return 500, {"ok": False, "code": "ollama_not_found", "output": "'ollama' was not found in PATH."}

        active_names: list[str] = []
        ps_ok, _, ps_data, _ = _http_json(OLLAMA_HOST, OLLAMA_PORT, "GET", "/api/ps", timeout=1.5)
        if ps_ok and isinstance(ps_data, dict):
            for m in ps_data.get("models", []):
                name = str(m.get("name") or "").strip()
                if name and MODEL_NAME_RE.match(name) and not name.startswith("-"):
                    active_names.append(name)
        else:
            try:
                ps_proc = subprocess.run(
                    [ollama_exe, "ps"],
                    timeout=5,
                    shell=False,
                    **_subprocess_kwargs(),
                )
                if ps_proc.returncode == 0:
                    for line in ps_proc.stdout.splitlines()[1:]:
                        parts = line.split()
                        if parts:
                            name = parts[0].strip()
                            if MODEL_NAME_RE.match(name) and not name.startswith("-"):
                                active_names.append(name)
            except Exception as exc:
                return 500, {"ok": False, "output": f"'ollama ps' failed: {exc}"}

        if not active_names:
            return 200, {
                "ok": True,
                "unloaded": [],
                "output": "No Ollama model is loaded.",
            }

        outputs: list[str] = []
        unloaded: list[str] = []
        all_ok = True
        for name in active_names:
            try:
                stop_proc = subprocess.run(
                    [ollama_exe, "stop", name],
                    timeout=15,
                    shell=False,
                    **_subprocess_kwargs(),
                )
                msg = (stop_proc.stdout or stop_proc.stderr or "").strip()
                if stop_proc.returncode == 0:
                    unloaded.append(name)
                    outputs.append(f"[OK] Unload {name}" + (f": {msg}" if msg else ""))
                else:
                    all_ok = False
                    outputs.append(f"[ERR] Unload {name}: {msg or stop_proc.returncode}")
            except Exception as exc:
                all_ok = False
                outputs.append(f"[ERR] Unload {name}: {exc}")

        return 200, {"ok": all_ok, "unloaded": unloaded, "output": "\n".join(outputs)}

    restart = payload.get("restart", False)
    applied_fast_ctx: int | None = None
    applied_heavy_ram: int | None = None
    applied_heavy_ctx: int | None = None

    if action == "start_fast" and "ctx" in payload and payload["ctx"] is not None:
        applied_fast_ctx = _clamp_int(payload.get("ctx"), 16384, 1024, 131072)
    elif action == "start_heavy":
        raw_ram = payload.get("ramLimitGb")
        if raw_ram is None:
            raw_ram = payload.get("ram_limit_gb")
        applied_heavy_ram = _clamp_int(raw_ram, 12, 4, 256)
        applied_heavy_ctx = _clamp_int(payload.get("ctx"), 16384, 1024, 131072)

    pwsh_exe = _resolve_pwsh()
    target_script = (
        SCRIPTS_DIR / "stop-llm.ps1"
        if action in ("shutdown_app", "stop_all")
        else SCRIPTS_DIR / "start-llm.ps1"
    )
    use_python_runner = _should_use_python_runner(pwsh_exe, target_script)

    if use_python_runner:
        from ..engine_runner import get_python_engine_runner

        runner = get_python_engine_runner()
        if action == "shutdown_app":
            _, stop_res = runner.stop_all()
            _close_this_program_soon()
            return 200, {
                "ok": True,
                "runner": "python",
                "output": f"Shutdown started: {stop_res.get('output', '')}",
            }
        if action == "stop_all":
            status_code, res = runner.stop_all()
            res["runner"] = "python"
            return status_code, res
        if action == "start_fast":
            status_code, res = runner.start_fast(ctx=applied_fast_ctx, restart=restart)
            res["runner"] = "python"
            if res.get("ok") and applied_fast_ctx is not None:
                get_gateway_coordinator().set_fast_num_ctx(applied_fast_ctx)
                res["ctx"] = applied_fast_ctx
            return status_code, res
        status_code, res = runner.start_heavy(
            ram_limit_gb=applied_heavy_ram or 12,
            ctx=applied_heavy_ctx or 16384,
            restart=restart,
        )
        res["runner"] = "python"
        if res.get("ok"):
            get_gateway_coordinator().set_heavy_tuning(
                ram_limit_gb=applied_heavy_ram, ctx=applied_heavy_ctx
            )
        return status_code, res

    if action == "shutdown_app":
        shutdown_cmd = [pwsh_exe, "-NoProfile", "-File", str(target_script)]

        def _delayed_shutdown() -> None:
            time.sleep(0.35)
            try:
                subprocess.Popen(
                    shutdown_cmd,
                    cwd=str(PROJECT_ROOT),
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=(
                        subprocess.CREATE_NO_WINDOW
                        if sys.platform == "win32" and hasattr(subprocess, "CREATE_NO_WINDOW")
                        else 0
                    ),
                )
            except Exception:
                pass

        threading.Thread(target=_delayed_shutdown, daemon=True).start()
        return 200, {
            "ok": True,
            "output": "Shutdown started: engines, tray icon and window are being closed.",
        }

    if action == "stop_all":
        cmd = [pwsh_exe, "-NoProfile", "-File", str(target_script), "-KeepUI"]
    elif action == "start_fast":
        cmd = [pwsh_exe, "-NoProfile", "-File", str(target_script), "-Mode", "fast"]
        if applied_fast_ctx is not None:
            cmd.extend(["-Ctx", str(applied_fast_ctx)])
        if restart:
            cmd.append("-Restart")
    else:
        cmd = [
            pwsh_exe,
            "-NoProfile",
            "-File",
            str(target_script),
            "-Mode",
            "heavy",
            "-RamLimitGB",
            str(applied_heavy_ram),
            "-Ctx",
            str(applied_heavy_ctx),
        ]
        if restart:
            cmd.append("-Restart")

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            timeout=110,
            shell=False,
            **_subprocess_kwargs(),
        )
        combined = "\n".join(
            part for part in ((proc.stdout or "").strip(), (proc.stderr or "").strip()) if part
        )
        ok = proc.returncode == 0
        if ok:
            coord = get_gateway_coordinator()
            if action == "start_fast" and applied_fast_ctx is not None:
                coord.set_fast_num_ctx(applied_fast_ctx)
            elif action == "start_heavy":
                coord.set_heavy_tuning(ram_limit_gb=applied_heavy_ram, ctx=applied_heavy_ctx)
        res_payload: dict[str, Any] = {
            "ok": ok,
            "exitCode": proc.returncode,
            "restarted": restart,
            "output": combined or f"Command '{action}' finished (exit {proc.returncode}).",
        }
        if applied_fast_ctx is not None:
            res_payload["ctx"] = applied_fast_ctx
        if applied_heavy_ram is not None:
            res_payload["ramLimitGb"] = applied_heavy_ram
            res_payload["ctx"] = applied_heavy_ctx
        return 200, res_payload
    except subprocess.TimeoutExpired as exc:
        out_txt = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        err_txt = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        return 504, {
            "ok": False,
            "output": f"Command '{action}' took more than 110 seconds.\n{out_txt}\n{err_txt}".strip(),
        }
    except Exception as exc:
        return 500, {"ok": False, "output": f"Command '{action}' could not start: {exc}"}


_GATEWAY_COORDINATOR_SINGLETON = GatewayEngineCoordinator()


def get_gateway_coordinator() -> GatewayEngineCoordinator:
    """Return the process-wide `GatewayEngineCoordinator` singleton."""
    return _GATEWAY_COORDINATOR_SINGLETON
