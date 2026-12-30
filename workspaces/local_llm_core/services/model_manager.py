"""Model inventory, SHA-256 verification and downloads authorized by the user."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import ipaddress
import json
import math
import os
import pathlib
import re
import secrets
import shutil
import threading
import time
import urllib.parse
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from ..cloud_guard import is_cloud_name, local_entries, refuse_cloud_model
from ..config import OLLAMA_BASE, OLLAMA_HOST, OLLAMA_PORT, PROJECT_ROOT
from . import memory_fit
from .telemetry import (
    _http_json,
    get_disk_telemetry,
    get_gpu_telemetry,
    get_ram_telemetry,
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming buffer for large weights of tens of GiB
_WEIGHT_EXTS = frozenset({".gguf", ".colibri", ".bin", ".safetensors"})
_MAX_SCAN_DEPTH = 3
_MODEL_CATALOG_FILE = PROJECT_ROOT / "config" / "model-catalog.json"
_ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "huggingface.co",
        "cdn-lfs.huggingface.co",
        "cdn-lfs-us-1.huggingface.co",
        "cdn-lfs.hf.co",
        "registry.ollama.ai",
        "objects.githubusercontent.com",
    }
)
_MANIFEST_NAME = "manifest.sha256.json"
_MANIFEST_LOCK = threading.Lock()
_PREPARED_LOCK = threading.Lock()
_PREPARED_DOWNLOADS: dict[str, dict[str, Any]] = {}
_PREPARED_TTL_SEC = 900.0
_ACTIVE_DOWNLOADS: set[str] = set()
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


def resolve_models_dir(explicit_dir: pathlib.Path | str | None = None) -> tuple[pathlib.Path, str]:
    """
    Resolve the folder of the models: `KRYPTOS_MODELS_DIR` first, otherwise `models/` in the project.
    """
    if explicit_dir is not None:
        raw = str(explicit_dir).strip()
        if not raw:
            raise ValueError("models_dir cannot be empty.")
        return pathlib.Path(raw).expanduser().resolve(), "explicit"

    for env_var in ("KRYPTOS_MODELS_DIR", "LOCAL_LLM_MODELS_DIR"):
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return pathlib.Path(env_val).expanduser().resolve(), env_var

    return (PROJECT_ROOT / "models").resolve(), "repo_default_models"


def _is_inside_dir(candidate: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        c = pathlib.Path(os.path.normcase(os.path.normpath(str(candidate.resolve()))))
        r = pathlib.Path(os.path.normcase(os.path.normpath(str(root.resolve()))))
        return c == r or c.is_relative_to(r)
    except Exception:
        return False


def _resolve_safe_model_path(models_dir: pathlib.Path, rel_path: str) -> pathlib.Path:
    raw = (rel_path or "").strip()
    if not raw:
        raise ValueError("Model relative path is required.")
    if "\x00" in raw or raw.startswith(("\\\\", "//")):
        raise PermissionError("Invalid or network model path rejected.")
    parts = [p for p in re.split(r"[\\/]+", raw) if p]
    if ".." in parts:
        raise PermissionError("Path traversal ('..') is forbidden in model verification.")
    cand_path = pathlib.Path(raw)
    if cand_path.is_absolute():
        resolved = cand_path.resolve()
    else:
        resolved = (models_dir / cand_path).resolve()
    if not _is_inside_dir(resolved, models_dir) or resolved == models_dir.resolve():
        raise PermissionError(
            f"Model path '{raw}' resolves outside configured KRYPTOS_MODELS_DIR '{models_dir}'."
        )
    return resolved


def compute_file_sha256(file_path: pathlib.Path) -> str:
    """Compute SHA-256 hex digest streaming in 1 MiB blocks."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            block = fh.read(_CHUNK_BYTES)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest().lower()


def _parse_modelfile(path: pathlib.Path) -> dict[str, Any]:
    base_from: str | None = None
    params: dict[str, str] = {}
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            upper = line.upper()
            if upper.startswith("FROM "):
                base_from = line[5:].strip()
            elif upper.startswith("PARAMETER "):
                rest = line[10:].strip().split(None, 1)
                if len(rest) == 2:
                    params[rest[0].strip()] = rest[1].strip()
    except OSError:
        pass
    return {
        "name": path.stem,
        "filename": path.name,
        "path": str(path),
        "from": base_from,
        "num_ctx": int(params["num_ctx"]) if params.get("num_ctx", "").isdigit() else None,
        "parameters": params,
    }


class ManifestUnreadableError(ValueError):
    """`manifest.sha256.json` exists but cannot be read: guessing would lose the digests it holds."""


def _read_manifest_doc(models_dir: pathlib.Path) -> dict[str, Any]:
    path = models_dir / _MANIFEST_NAME
    if not path.is_file():
        return {}
    try:
        # From bytes, `json` also accepts the BOM and the UTF-16 that PowerShell writes.
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ManifestUnreadableError(f"{_MANIFEST_NAME} cannot be read ({exc}). Repair or remove it.") from exc
    if not isinstance(doc, dict):
        raise ManifestUnreadableError(f"{_MANIFEST_NAME} is not a JSON object. Repair or remove it.")
    return doc


def _set_manifest_digest(models_dir: pathlib.Path, rel_path: str, digest: str | None) -> str | None:
    """Write (or, with `None`, forget) the digest of one file; returns the digest it had before."""
    with _MANIFEST_LOCK:
        doc = _read_manifest_doc(models_dir)
        files = doc.get("files")
        if not isinstance(files, dict):
            # Older flat layout: {"name.gguf": "<sha256>"}.
            flat = bool(doc) and all(isinstance(value, str) for value in doc.values())
            files, doc = (doc, {}) if flat else ({}, doc)
        previous = files.get(rel_path)
        if isinstance(previous, dict):
            previous = previous.get("sha256")
        if previous == digest:
            return previous
        files = {key: value for key, value in files.items() if key != rel_path}
        if digest is not None:
            files[rel_path] = digest
        path = models_dir / _MANIFEST_NAME
        tmp = path.with_name(f".{_MANIFEST_NAME}.{secrets.token_hex(4)}.tmp")
        try:
            tmp.write_text(json.dumps({**doc, "files": files}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return previous


def load_offline_sha256_manifest(models_dir: pathlib.Path) -> dict[str, str]:
    """
    Load expected SHA-256 hashes from `manifest.sha256.json` or `SHA256SUMS` in `models_dir`.
    Keys are normalized POSIX-style relative paths.
    """
    expected: dict[str, str] = {}
    data = _read_manifest_doc(models_dir)
    entries = data.get("files", data)
    if isinstance(entries, dict):
        for rel_k, val in entries.items():
            digest = val.get("sha256", "") if isinstance(val, dict) else val
            if isinstance(digest, str) and _SHA256_HEX_RE.fullmatch(digest.strip()):
                expected[str(rel_k).replace("\\", "/").removeprefix("./")] = digest.strip().lower()

    sums_file = models_dir / "SHA256SUMS"
    if sums_file.is_file():
        try:
            raw_sums = sums_file.read_bytes()
            for raw_line in raw_sums.decode(json.detect_encoding(raw_sums), errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split(None, 1)
                if len(parts) == 2 and _SHA256_HEX_RE.fullmatch(parts[0].strip()):
                    rel_part = parts[1].strip().lstrip("*").replace("\\", "/").removeprefix("./")
                    expected.setdefault(rel_part, parts[0].strip().lower())
        except OSError:
            pass

    return expected


def get_airgapped_inventory(models_dir: pathlib.Path | str | None = None) -> dict[str, Any]:
    """
    Scan `KRYPTOS_MODELS_DIR` (or fallback repo `models/`) offline for GGUF/Colibri
    weights, Modelfiles, and local SHA-256 manifest entries without any network I/O.
    """
    resolved_dir, source = resolve_models_dir(models_dir)
    warnings: list[str] = []
    manifest_hashes: dict[str, str] = {}
    try:
        manifest_hashes = load_offline_sha256_manifest(resolved_dir)
    except ManifestUnreadableError as exc:
        warnings.append(str(exc))

    weights: list[dict[str, Any]] = []
    modelfiles: list[dict[str, Any]] = []
    seen_modelfiles: set[str] = set()

    if resolved_dir.is_dir():
        root_parts = len(resolved_dir.parts)
        for walk_root, dirs, files in os.walk(resolved_dir):
            cur_path = pathlib.Path(walk_root)
            depth = len(cur_path.parts) - root_parts
            if depth >= _MAX_SCAN_DEPTH:
                dirs[:] = []
            else:
                dirs[:] = [d for d in sorted(dirs) if not d.startswith(".")]

            for fname in sorted(files):
                fpath = cur_path / fname
                rel = fpath.relative_to(resolved_dir).as_posix()
                ext = fpath.suffix.lower()
                if ext in _WEIGHT_EXTS:
                    try:
                        size_bytes = fpath.stat().st_size
                    except OSError:
                        size_bytes = 0
                    weights.append(
                        {
                            "name": fname,
                            "relative_path": rel,
                            "rel_path": rel,
                            "format": ext.lstrip("."),
                            "ext": ext.lstrip("."),
                            "size_bytes": size_bytes,
                            "size_gb": round(size_bytes / (1024**3), 2),
                            "manifest_sha256": manifest_hashes.get(rel),
                        }
                    )
                elif fname.endswith(".Modelfile") or ext == ".modelfile":
                    seen_modelfiles.add(str(fpath.resolve()))
                    modelfiles.append(_parse_modelfile(fpath))

    # Also include repo-tracked Modelfile templates if scanning external KRYPTOS_MODELS_DIR
    repo_modelfiles_dir = (PROJECT_ROOT / "models" / "modelfiles").resolve()
    if repo_modelfiles_dir.is_dir():
        for mf in sorted(repo_modelfiles_dir.glob("*.Modelfile")):
            if str(mf.resolve()) not in seen_modelfiles:
                modelfiles.append(_parse_modelfile(mf))

    for env_name in ("APPDATA", "LOCALAPPDATA"):
        app_dir = os.environ.get(env_name, "").strip()
        if app_dir and _is_inside_dir(resolved_dir, pathlib.Path(app_dir)):
            warnings.append(
                f"KRYPTOS_MODELS_DIR '{resolved_dir}' is inside %{env_name}%; "
                "configure an external path for multi-GiB weights."
            )

    return {
        "ok": True,
        "models_dir": str(resolved_dir),
        "models_dir_exists": resolved_dir.is_dir(),
        "models_dir_source": source,
        "models": weights,
        "modelfiles": modelfiles,
        "manifest_entries": len(manifest_hashes),
        "count": len(weights),
        "warnings": warnings,
    }


def verify_model_sha256(
    rel_path: str,
    expected_sha256: str | None = None,
    *,
    models_dir: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """
    Verify a model weight file offline against an expected SHA-256 hex digest
    (explicitly supplied or loaded from `manifest.sha256.json` / `SHA256SUMS`).
    """
    resolved_dir, source = resolve_models_dir(models_dir)
    target = _resolve_safe_model_path(resolved_dir, rel_path)
    norm_rel = target.relative_to(resolved_dir).as_posix()

    if not target.is_file():
        return {
            "ok": False,
            "verified": False,
            "status": "MISSING",
            "models_dir": str(resolved_dir),
            "models_dir_source": source,
            "path": norm_rel,
            "rel_path": norm_rel,
            "error": f"Model file not found: {norm_rel}",
        }

    size_bytes = target.stat().st_size
    size_gb = round(size_bytes / (1024**3), 2)
    expected = (expected_sha256 or "").strip().lower()
    if not expected:
        expected = load_offline_sha256_manifest(resolved_dir).get(norm_rel, "")

    if not expected:
        actual = compute_file_sha256(target)
        return {
            "ok": True,
            "verified": False,
            "status": "UNVERIFIED_NO_MANIFEST",
            "models_dir": str(resolved_dir),
            "models_dir_source": source,
            "path": norm_rel,
            "rel_path": norm_rel,
            "size_bytes": size_bytes,
            "size_gb": size_gb,
            "expected_sha256": None,
            "actual_sha256": actual,
            "computed_sha256": actual,
        }

    if not _SHA256_HEX_RE.fullmatch(expected):
        raise ValueError(
            "Valid 64-char hex SHA-256 digest is required (either in request or manifest.sha256.json)."
        )

    actual = compute_file_sha256(target)
    matched = secrets.compare_digest(actual, expected)
    return {
        "ok": matched,
        "verified": matched,
        "status": "VERIFIED" if matched else "MISMATCH",
        "models_dir": str(resolved_dir),
        "models_dir_source": source,
        "path": norm_rel,
        "rel_path": norm_rel,
        "size_bytes": size_bytes,
        "size_gb": size_gb,
        "expected_sha256": expected,
        "actual_sha256": actual,
        "computed_sha256": actual,
    }


def pin_model_sha256(
    rel_path: str,
    expected_sha256: str | None = None,
    *,
    models_dir: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """
    Compute the offline SHA-256 digest of a local model artifact and pin it
    into `<models_dir>/manifest.sha256.json`.
    """
    resolved_dir, source = resolve_models_dir(models_dir)
    target = _resolve_safe_model_path(resolved_dir, rel_path)
    norm_rel = target.relative_to(resolved_dir).as_posix()

    if not target.is_file():
        return {
            "ok": False,
            "pinned": False,
            "status": "MISSING",
            "path": norm_rel,
            "rel_path": norm_rel,
            "error": f"Model file not found: {norm_rel}",
        }

    actual = compute_file_sha256(target)
    expected = (expected_sha256 or "").strip().lower()
    if expected:
        if not _SHA256_HEX_RE.fullmatch(expected):
            raise ValueError("Valid 64-char hex SHA-256 digest is required when expected_sha256 is supplied.")
        if not secrets.compare_digest(actual, expected):
            return {
                "ok": False,
                "pinned": False,
                "status": "MISMATCH",
                "path": norm_rel,
                "rel_path": norm_rel,
                "expected_sha256": expected,
                "actual_sha256": actual,
                "computed_sha256": actual,
                "error": "Computed SHA-256 does not match supplied expected_sha256.",
            }

    previous = _set_manifest_digest(resolved_dir, norm_rel, actual)
    size_bytes = target.stat().st_size
    return {
        "ok": True,
        "pinned": True,
        "verified": True,
        "status": "VERIFIED",
        "models_dir": str(resolved_dir),
        "models_dir_source": source,
        "path": norm_rel,
        "rel_path": norm_rel,
        "size_bytes": size_bytes,
        "size_gb": round(size_bytes / (1024**3), 2),
        "sha256": actual,
        "expected_sha256": actual,
        "actual_sha256": actual,
        "computed_sha256": actual,
        "previous_sha256": previous if previous != actual else None,
        "manifest_path": str(resolved_dir / _MANIFEST_NAME),
    }


def load_model_catalog(catalog_path: pathlib.Path | None = None) -> list[dict[str, Any]]:
    """Load curated model entries from `config/model-catalog.json`."""
    target = catalog_path or _MODEL_CATALOG_FILE
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    models = raw.get("models") if isinstance(raw, dict) else raw
    if not isinstance(models, list):
        return []
    return [dict(item) for item in models if isinstance(item, dict) and item.get("id")]


_CATALOG_LABELS = {
    "fits": ("optimal", "Fits in video memory with room for the conversation."),
    "partly": ("tight", "Uses the memory of the computer too: slower than on the card alone."),
    "does_not_fit": ("too_large", "Needs more memory than this computer has."),
    "unknown": ("unknown", "The memory of this graphics card is not known: nothing can be promised."),
}


def _classify_catalog_fit(entry: dict[str, Any], fit: dict[str, Any], disk_free_gb: float) -> tuple[str, str]:
    disk_req = float(entry.get("disk_required_gb") or 0.0)
    if disk_free_gb > 0.0 and disk_req > disk_free_gb:
        return "too_large", f"Requires {disk_req} GB disk ({disk_free_gb} GB free)."
    return _CATALOG_LABELS[fit["outcome"]]


def get_annotated_model_catalog(
    *,
    catalog_path: pathlib.Path | None = None,
    models_dir: pathlib.Path | str | None = None,
    gpu: dict[str, Any] | None = None,
    ram: dict[str, Any] | None = None,
    disk: dict[str, Any] | None = None,
    ollama_tags: list[str] | None = None,
) -> dict[str, Any]:
    """
    Return the curated catalog annotated with `fits_hardware` (`optimal | tight | too_large | unknown`)
    and `installed`, omitting external download URLs from the API payload.
    """
    gpu_data = gpu if gpu is not None else get_gpu_telemetry()
    ram_data = ram if ram is not None else get_ram_telemetry()
    disk_data = disk if disk is not None else get_disk_telemetry()

    vram_total = float(gpu_data.get("vramTotalGb") or gpu_data.get("memoryTotalGb") or 0.0)
    ram_total = float(ram_data.get("totalGb") or 0.0)
    disk_free = float(disk_data.get("freeGb") or 0.0)

    inventory = get_airgapped_inventory(models_dir)
    local_names = {str(m.get("name") or "").lower() for m in inventory.get("models", [])}

    if ollama_tags is None:
        ol_ok, _, tags_data, _ = _http_json(OLLAMA_HOST, OLLAMA_PORT, "GET", "/api/tags", timeout=0.4)
        installed_ollama = (
            {str(m.get("name") or "").lower() for m in local_entries(tags_data)}
            if ol_ok and isinstance(tags_data, dict)
            else set()
        )
    else:
        installed_ollama = {t.lower() for t in ollama_tags}

    annotated: list[dict[str, Any]] = []
    for raw_entry in load_model_catalog(catalog_path):
        fit = evaluate_model_fit(
            raw_entry.get("disk_required_gb"),
            quant=str(raw_entry.get("quant") or "Q4_K_M"),
            hardware=_hardware_from_telemetry(gpu_data, ram_data),
        )
        fits, reason = _classify_catalog_fit(raw_entry, fit, disk_free)
        backend = str(raw_entry.get("backend") or "ollama").lower()
        installed = False
        if backend == "ollama":
            tag = str(raw_entry.get("ollama_tag") or "").lower()
            installed = bool(tag and (tag in installed_ollama or f"{tag}:latest" in installed_ollama))
        else:
            fname = str(raw_entry.get("filename") or "").lower()
            installed = bool(fname and fname in local_names)

        # Strip external download_url from UI/API response to keep SPA external-URL-free
        public_entry = {k: v for k, v in raw_entry.items() if k != "download_url"}
        public_entry["has_download_source"] = bool(
            raw_entry.get("ollama_tag") if backend == "ollama" else raw_entry.get("download_url")
        )
        public_entry["fits_hardware"] = fits
        public_entry["fits_reason"] = reason
        public_entry["hardware_fit"] = fit
        public_entry["installed"] = installed
        annotated.append(public_entry)

    return {
        "ok": True,
        "hardware": {
            "gpu_name": gpu_data.get("name"),
            "vram_total_gb": vram_total,
            "ram_total_gb": ram_total,
            "disk_free_gb": disk_free,
        },
        "models": annotated,
        "count": len(annotated),
    }


def _is_allowlisted_host(host: str) -> bool:
    clean = (host or "").strip().strip("[]").lower().rstrip(".")
    if not clean:
        return False
    # Block decimal/octal/hex numeric IP obfuscations (e.g. 2130706433, 0177.0.0.1, 0x7f000001)
    if re.fullmatch(r"(?:0x[0-9a-f]+|\d+|(?:0[0-7]+\.){1,3}0?[0-7]+)", clean):
        return False
    try:
        ipaddress.ip_address(clean.split("%", 1)[0])
        return False
    except ValueError:
        pass
    if clean in _ALLOWED_DOWNLOAD_HOSTS:
        return True
    return clean.endswith((".huggingface.co", ".hf.co"))


def _validate_allowlisted_download_url(raw_url: str) -> str:
    trimmed = (raw_url or "").strip()
    if any(ch in trimmed for ch in ("\r", "\n", "\x00")):
        raise PermissionError("Control characters are forbidden in download URL.")
    parsed = urllib.parse.urlsplit(trimmed)
    if parsed.username is not None or parsed.password is not None:
        raise PermissionError("Userinfo credentials are forbidden in download URLs.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise PermissionError("Malformed port in download URL.") from exc
    if port is not None and port != 443:
        raise PermissionError(f"Non-HTTPS standard port '{port}' is forbidden.")
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not _is_allowlisted_host(host):
        raise PermissionError(f"Download host '{host or 'unknown'}' is not in the safe HTTPS allowlist.")
    return trimmed


def _hardware_from_telemetry(gpu: dict[str, Any], ram: dict[str, Any]) -> dict[str, Any]:
    return {
        "vram_total_gb": gpu.get("vramTotalGb") or gpu.get("memoryTotalGb"),
        "vram_known": gpu.get("vramKnown", True),
        "unified_memory": gpu.get("unifiedMemory", False),
        "ram_total_gb": ram.get("totalGb"),
        "ram_free_gb": ram.get("freeGb"),
    }


_FIT_LIGHTS: dict[memory_fit.Outcome, tuple[str, str, str, str]] = {
    "fits": ("🟢", "green", "gpu_fluid", "Fits in video memory"),
    "partly": ("🟡", "yellow", "hybrid_offload", "Fits partly in the computer's memory: slower"),
    "does_not_fit": ("🔴", "red", "too_heavy", "Does not fit: too large for this computer"),
    "unknown": ("⚪", "unknown", "unknown", "Memory or size not known"),
}


def evaluate_model_fit(
    model_size_gb: float | None,
    quant: str = "Q4_K_M",
    hardware: dict[str, Any] | None = None,
    *,
    ctx: int = 4096,
    kv_quant: str = "q8_0",
) -> dict[str, Any]:
    """Say whether a model fits (see `memory_fit`) and give a rough idea of its speed."""
    if hardware is None:
        hardware = _hardware_from_telemetry(get_gpu_telemetry(), get_ram_telemetry())
    vram = float(hardware.get("vram_total_gb") or 0.0)
    ram_free = float(hardware.get("ram_free_gb") or hardware.get("ram_total_gb") or 0.0)
    ram_total = float(hardware.get("ram_total_gb") or ram_free)
    memory = memory_fit.describe_memory(
        vram,
        ram_total,
        ram_free_gb=ram_free,
        unified=bool(hardware.get("unified_memory")),
        vram_known=bool(hardware.get("vram_known", True)),
    )

    weights = float(model_size_gb or 0.0)
    outcome: memory_fit.Outcome = "unknown"
    required_gb = est_tok_s = None
    if math.isfinite(weights) and weights > 0:
        geometry = memory_fit.geometry_from_weights(weights)
        required = memory_fit.needed_gb(weights, geometry, max(1024, int(ctx)), kv_quant, memory.margin_gb)
        required_gb = round(required, 2)
        outcome = memory_fit.judge(required, memory)
        bandwidth = float(
            hardware.get("mem_bandwidth_gbps") or (180.0 if memory.unified else 320.0 if vram >= 6.0 else 45.0)
        )
        if outcome == "fits":
            est_tok_s = round(min(120.0, bandwidth / weights * 0.65), 1)
        elif outcome == "partly":
            est_tok_s = round(max(6.0, min(18.0, 18.0 - (required - memory.video_gb) * 0.8)), 1)
        elif outcome == "does_not_fit":
            est_tok_s = round(max(0.8, min(4.0, 4.0 * (memory.video_gb + ram_free) / required)), 1)

    emoji, level, status, label = _FIT_LIGHTS[outcome]
    return {
        "outcome": outcome,
        "emoji": emoji,
        "level": level,
        "status": status,
        "label": label,
        "quant": quant,
        "required_gb": required_gb,
        "available_vram_gb": round(memory.video_gb, 2),
        "free_ram_gb": round(ram_free, 2),
        "est_tok_s": est_tok_s,
        **({"unified_memory": True, "unified_cap_gb": memory.video_gb} if memory.unified else {}),
    }


_UNKNOWN_LICENSE = "unknown"
_OLLAMA_PART = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_OLLAMA_NAME_RE = re.compile(
    rf"(?:(?:[A-Za-z0-9][A-Za-z0-9_-]*)/|(?:hf\.co|huggingface\.co)/{_OLLAMA_PART}/)?"
    rf"{_OLLAMA_PART}(?::{_OLLAMA_PART})?"
)
_BAD_FILE_NAME_RE = re.compile(
    r"""[\x00-\x1f<>:"/\\|?*%]|[. ]$|^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)""", re.IGNORECASE
)


def _sse(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _size_gb(size_bytes: int | None) -> float | None:
    return round(size_bytes / (1024**3), 2) if size_bytes else None


def _parse_size(raw: str | None) -> int | None:
    return int(raw) if raw and raw.isascii() and raw.isdigit() and int(raw) > 0 else None


def _digest_or_none(raw: Any) -> str | None:
    digest = str(raw or "").strip().strip('"').lower()
    return digest if _SHA256_HEX_RE.fullmatch(digest) else None


async def _head_with_safe_redirects(
    url: str,
    client: httpx.AsyncClient,
    *,
    max_hops: int = 5,
) -> tuple[httpx.Response, str | None, int | None]:
    """Follow allowlisted redirects; returns the last answer with the digest and size published on the way.

    Hugging Face publishes `X-Linked-Etag` (SHA-256) and `X-Linked-Size` on its own redirect, not on the
    answer of the file server that follows.
    """
    current = _validate_allowlisted_download_url(url)
    digest: str | None = None
    size: int | None = None
    for _ in range(max_hops):
        resp = await client.head(current, follow_redirects=False, headers={"Accept-Encoding": "identity"})
        digest = digest or _digest_or_none(resp.headers.get("x-linked-etag"))
        size = size or _parse_size(resp.headers.get("x-linked-size"))
        location = resp.headers.get("location")
        if resp.status_code not in _REDIRECT_CODES or not location:
            return resp, digest, size or _parse_size(resp.headers.get("content-length"))
        current = _validate_allowlisted_download_url(urllib.parse.urljoin(current, location))
    raise PermissionError("Too many redirects during model download pre-flight.")


def _ollama_has_model(name: str) -> bool:
    ok, _, data, _ = _http_json(OLLAMA_HOST, OLLAMA_PORT, "GET", "/api/tags", timeout=1.5)
    if not ok or not isinstance(data, dict):
        return False
    wanted = (name if ":" in name.rpartition("/")[2] else f"{name}:latest").lower()
    return any(str(item.get("name") or "").lower() == wanted for item in local_entries(data))


def _safe_download_name(raw_name: str) -> str:
    name = raw_name if raw_name.lower().endswith(".gguf") else f"{raw_name}.gguf"
    if _BAD_FILE_NAME_RE.search(name):
        raise ValueError(f"File name {name!r} is not valid on every system.")
    return name


async def prepare_model_download(
    *,
    model_id: str | None = None,
    custom_url: str | None = None,
    ollama_tag: str | None = None,
    models_dir: pathlib.Path | str | None = None,
    head_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Look before downloading: size, digest, licence, free disk and what is already there.

    A value that nobody published is `None` (or licence `unknown`): `estimated_gb` is the only guess.
    """
    entry: dict[str, Any] = {}
    if model_id:
        entry = next((item for item in load_model_catalog() if item.get("id") == model_id), {})
        if not entry and not custom_url and not ollama_tag:
            raise LookupError(f"Catalog model_id '{model_id}' not found.")

    tag = ""
    if ollama_tag or (entry and not custom_url and str(entry.get("backend") or "ollama").lower() == "ollama"):
        tag = str(ollama_tag or entry.get("ollama_tag") or "").strip(" ")
    raw_url = "" if tag else str(custom_url or entry.get("download_url") or "").strip()
    # The licence and the size in the catalogue belong to the catalogue model, not to what the caller typed.
    if (ollama_tag and ollama_tag != entry.get("ollama_tag")) or (custom_url and custom_url != entry.get("download_url")):
        entry = {}

    resolved_dir, _ = resolve_models_dir(models_dir)
    client = head_client or httpx.AsyncClient(follow_redirects=False, timeout=20.0)
    try:
        if tag:
            if _OLLAMA_NAME_RE.fullmatch(tag) is None:
                raise PermissionError(
                    f"Ollama name {tag!r} is not allowed: use name[:tag], user/name[:tag] or hf.co/owner/name[:tag]."
                )
            if is_cloud_name(tag):
                raise PermissionError(f"'{tag}' runs on Ollama's servers, not on this computer.")
            # Ollama says the size only when the download starts.
            exact_bytes = etag = expected_sha = filename = None
            resume_offset = 0
            target_exists = await asyncio.to_thread(_ollama_has_model, tag)
            backend, source_url, default_id = "ollama", f"ollama://{tag}", tag
        elif raw_url:
            source_url = _validate_allowlisted_download_url(raw_url)
            url_name = pathlib.PurePosixPath(urllib.parse.urlsplit(source_url).path).name
            filename = _safe_download_name(str(entry.get("filename") or urllib.parse.unquote(url_name) or "model"))
            target = _resolve_safe_model_path(resolved_dir, filename)
            resp, published_sha, exact_bytes = await _head_with_safe_redirects(source_url, client)
            if resp.status_code >= 400:
                raise RuntimeError(f"HEAD preflight failed with HTTP {resp.status_code}.")
            etag = (resp.headers.get("etag") or "").strip() or None
            expected_sha = _digest_or_none(entry.get("expected_sha256")) or published_sha
            part_path = resolved_dir / ".downloads" / f"{filename}.part"
            resume_offset = part_path.stat().st_size if part_path.is_file() else 0
            target_exists = target.exists()
            backend, default_id = "gguf", target.stem
        else:
            raise ValueError("Specify a valid model_id, custom_url, or ollama_tag.")
    finally:
        if head_client is None:
            await client.aclose()

    resolved_dir.mkdir(parents=True, exist_ok=True)
    free_disk_bytes = int(shutil.disk_usage(resolved_dir).free)
    estimated_gb = _size_gb(exact_bytes) or (float(entry["disk_required_gb"]) if entry.get("disk_required_gb") else None)
    needed_bytes = exact_bytes or (int(estimated_gb * 1024**3) if estimated_gb else None)
    resolved_id = str(entry.get("id") or default_id)
    license_spdx = str(entry.get("license_spdx") or _UNKNOWN_LICENSE)

    token = secrets.token_urlsafe(24)
    with _PREPARED_LOCK:
        _cleanup_expired_prepared_locked()
        _PREPARED_DOWNLOADS[token] = {
            "model_id": resolved_id,
            "backend": backend,
            "ollama_tag": tag or None,
            "source_url": source_url,
            "filename": filename,
            "exact_bytes": exact_bytes,
            "etag": etag,
            "expected_sha256": expected_sha,
            "expires_at": time.monotonic() + _PREPARED_TTL_SEC,
        }

    return {
        "ok": True,
        "download_token": token,
        "model_id": resolved_id,
        "backend": backend,
        "source_url": source_url,
        "filename": filename,
        "exact_bytes": exact_bytes,
        "exact_gb": _size_gb(exact_bytes),
        "estimated_gb": estimated_gb,
        "free_disk_bytes": free_disk_bytes,
        "free_disk_gb": round(free_disk_bytes / (1024**3), 2),
        "sufficient_disk": _enough_disk(free_disk_bytes, needed_bytes, resume_offset) if needed_bytes else None,
        "resume_offset_bytes": resume_offset,
        "target_exists": target_exists,
        "etag": etag,
        "license_spdx": license_spdx,
        "expected_sha256": expected_sha,
        "hardware_fit": evaluate_model_fit(needed_bytes / 1024**3 if needed_bytes else None),
    }


def _enough_disk(free_bytes: int, total_bytes: int, already_there: int) -> bool:
    return free_bytes >= max(0, total_bytes - already_there) * 1.10


def _cleanup_expired_prepared_locked() -> None:
    now = time.monotonic()
    for token in [k for k, v in _PREPARED_DOWNLOADS.items() if now >= v["expires_at"]]:
        del _PREPARED_DOWNLOADS[token]


class _DownloadError(Exception):
    """A download that stopped, with the code the page uses to explain it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def stream_resumable_model_download(
    download_token: str,
    *,
    confirm_authorize: bool,
    confirm_overwrite: bool = False,
    models_dir: pathlib.Path | str | None = None,
    ollama_base: str = OLLAMA_BASE,
    http_client: httpx.AsyncClient | None = None,
) -> AsyncIterator[bytes]:
    """Run a prepared download and stream its progress; the only way in which a model enters the computer."""
    if confirm_authorize is not True:
        yield _sse({"stage": "error", "code": "consent_required", "error": "Explicit authorization required."})
        return
    with _PREPARED_LOCK:
        _cleanup_expired_prepared_locked()
        prepared = _PREPARED_DOWNLOADS.get(download_token)
    if prepared is None:
        yield _sse({"stage": "error", "code": "invalid_token", "error": "Prepared download token expired or invalid."})
        return

    model_id = str(prepared["model_id"])
    base = {"model_id": model_id, "backend": prepared["backend"]}
    resolved_dir, _ = resolve_models_dir(models_dir)
    key = str(prepared["ollama_tag"] or os.path.normcase(resolved_dir / str(prepared["filename"])))
    own_client = http_client is None
    client = http_client or httpx.AsyncClient(follow_redirects=False, timeout=600.0)
    claimed = False
    try:
        with _PREPARED_LOCK:
            if key in _ACTIVE_DOWNLOADS:
                raise _DownloadError("already_downloading", "This model is already being downloaded.")
            _ACTIVE_DOWNLOADS.add(key)
            claimed = True

        def use_token() -> None:
            # Only now: a request refused for lack of confirmation or space can be repeated with the same token.
            with _PREPARED_LOCK:
                if _PREPARED_DOWNLOADS.pop(download_token, None) is None:
                    raise _DownloadError("invalid_token", "Prepared download token expired or invalid.")

        steps = (
            _pull_with_ollama(prepared, ollama_base, confirm_overwrite, use_token)
            if prepared["backend"] == "ollama"
            else _download_file(prepared, resolved_dir, client, confirm_overwrite, use_token)
        )
        async for step in steps:
            yield _sse({**base, **step})
    except _DownloadError as exc:
        yield _sse({**base, "stage": "error", "code": exc.code, "error": str(exc)})
    except PermissionError as exc:
        # Our own refusals have no system error number.
        code = "blocked_host" if exc.errno is None else "file_error"
        yield _sse({**base, "stage": "error", "code": code, "error": str(exc)})
    except OSError as exc:
        code = "insufficient_disk" if exc.errno == errno.ENOSPC else "file_error"
        yield _sse({**base, "stage": "error", "code": code, "error": f"Download failed: {exc}"})
    except Exception as exc:  # noqa: BLE001
        message = str(exc) or type(exc).__name__
        yield _sse({**base, "stage": "error", "code": "download_failed", "error": f"Download failed: {message}"})
    finally:
        if claimed:
            with _PREPARED_LOCK:
                _ACTIVE_DOWNLOADS.discard(key)
        if own_client:
            await client.aclose()


def _refuse_overwrite(name: str) -> _DownloadError:
    return _DownloadError("target_exists", f"'{name}' is already on this computer: confirm to replace it.")


async def _pull_with_ollama(
    prepared: dict[str, Any], ollama_base: str, confirm_overwrite: bool, use_token: Callable[[], None]
) -> AsyncIterator[dict[str, Any]]:
    tag = str(prepared["ollama_tag"])
    if reason := await asyncio.to_thread(refuse_cloud_model, ollama_base, tag):
        raise _DownloadError("cloud_model_refused", reason)
    if not confirm_overwrite and await asyncio.to_thread(_ollama_has_model, tag):
        raise _refuse_overwrite(tag)
    use_token()
    yield {"stage": "starting", "status": "initializing", "pct": 0}
    async with (
        httpx.AsyncClient(base_url=ollama_base, timeout=600.0, trust_env=False) as engine,
        engine.stream("POST", "/api/pull", json={"name": tag, "stream": True}) as resp,
    ):
        if resp.status_code >= 400:
            detail = (await resp.aread()).decode("utf-8", errors="replace")
            raise _DownloadError("engine_error", f"Ollama pull failed (HTTP {resp.status_code}): {detail}")
        succeeded = False
        async for line in resp.aiter_lines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                raise _DownloadError("engine_error", str(event["error"]))
            succeeded = event.get("status") == "success"
            completed, total = int(event.get("completed") or 0), int(event.get("total") or 0)
            yield {
                "stage": "downloading",
                "status": str(event.get("status") or "pulling"),
                "completed": completed,
                "total": total,
                "pct": round(completed / total * 100.0, 1) if total else 0.0,
            }
    if not succeeded:
        raise _DownloadError("incomplete", "Ollama stopped before the end: start again to continue.")
    # Ollama checks its own files; Kryptos Core has compared nothing, so it does not say "verified".
    yield {"stage": "completed", "status": "UNVERIFIED_NO_MANIFEST", "pct": 100, "verified": False, "checked_by": "ollama"}


async def _download_file(
    prepared: dict[str, Any],
    models_dir: pathlib.Path,
    client: httpx.AsyncClient,
    confirm_overwrite: bool,
    use_token: Callable[[], None],
) -> AsyncIterator[dict[str, Any]]:
    filename = str(prepared["filename"])
    exact_bytes: int | None = prepared["exact_bytes"]
    etag: str | None = prepared["etag"]
    target_path = _resolve_safe_model_path(models_dir, filename)
    downloads_dir = models_dir / ".downloads"
    part_path = downloads_dir / f"{filename}.part"
    meta_path = downloads_dir / f"{filename}.part.meta.json"

    if target_path.exists() and not confirm_overwrite:
        raise _refuse_overwrite(filename)
    offset = _usable_part_size(part_path, meta_path, etag, exact_bytes)
    if exact_bytes and not _enough_disk(int(shutil.disk_usage(models_dir).free), exact_bytes, offset):
        raise _DownloadError("insufficient_disk", "Insufficient free disk space (10% safety margin required).")
    use_token()
    downloads_dir.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps({"etag": etag}), encoding="utf-8")

    yield {
        "stage": "starting",
        "status": "resuming" if offset else "initializing",
        "resume_offset": offset,
        "pct": round(offset / exact_bytes * 100.0, 1) if exact_bytes else 0.0,
    }
    if not exact_bytes or offset < exact_bytes:
        async for step in _fetch_into_part(prepared, client, part_path, offset):
            yield step

    yield {"stage": "verifying", "status": "verifying_sha256", "pct": 99.0}
    actual_sha = await asyncio.to_thread(compute_file_sha256, part_path)
    expected_sha: str | None = prepared["expected_sha256"]
    if expected_sha and not secrets.compare_digest(actual_sha, expected_sha):
        part_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        raise _DownloadError("sha256_mismatch", f"SHA-256 mismatch! Expected {expected_sha}, got {actual_sha}.")

    if target_path.exists() and not confirm_overwrite:
        raise _refuse_overwrite(filename)
    # Forget the digest of the file being replaced; without a published one there is nothing to compare with.
    _set_manifest_digest(models_dir, filename, None)
    os.replace(part_path, target_path)
    meta_path.unlink(missing_ok=True)
    if expected_sha:
        _set_manifest_digest(models_dir, filename, actual_sha)
    yield {
        "stage": "completed",
        "status": "VERIFIED" if expected_sha else "UNVERIFIED_NO_MANIFEST",
        "pct": 100.0,
        "verified": bool(expected_sha),
        "path": filename,
        "sha256": actual_sha,
    }


def _usable_part_size(
    part_path: pathlib.Path, meta_path: pathlib.Path, etag: str | None, exact_bytes: int | None
) -> int:
    """Bytes already there that belong to this same file; a part from another version is removed."""
    if not part_path.is_file():
        return 0
    size = part_path.stat().st_size
    try:
        saved_etag = json.loads(meta_path.read_text(encoding="utf-8")).get("etag")
    except (OSError, ValueError, AttributeError):
        saved_etag = None
    if (etag and saved_etag and saved_etag != etag) or (exact_bytes and size > exact_bytes):
        part_path.unlink()
        return 0
    return size


async def _fetch_into_part(
    prepared: dict[str, Any], client: httpx.AsyncClient, part_path: pathlib.Path, offset: int
) -> AsyncIterator[dict[str, Any]]:
    """Write the missing bytes; returns normally only when the part has the size the server declared."""
    exact_bytes: int | None = prepared["exact_bytes"]
    etag: str | None = prepared["etag"]
    current_url = str(prepared["source_url"])
    for _ in range(8):
        current_url = _validate_allowlisted_download_url(current_url)
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
            if etag and not etag.startswith("W/"):
                headers["If-Range"] = etag
        async with client.stream("GET", current_url, headers=headers) as resp:
            if resp.status_code in _REDIRECT_CODES:
                location = resp.headers.get("location")
                if not location:
                    raise _DownloadError("download_failed", "Empty redirect location.")
                current_url = urllib.parse.urljoin(current_url, location)
                continue
            range_start, total = _parse_content_range(resp.headers.get("content-range"))
            if resp.status_code == 416 and offset:
                if total == offset:
                    return
                offset = 0
                continue
            if resp.status_code >= 400:
                raise _DownloadError("download_failed", f"Download failed with HTTP {resp.status_code}.")
            if resp.status_code == 206:
                if not offset or range_start != offset or (exact_bytes and total not in (None, exact_bytes)):
                    if not offset:
                        raise _DownloadError("download_failed", "The server sent a range nobody asked for.")
                    offset = 0
                    continue
            else:
                offset = 0
                total = _parse_size(resp.headers.get("content-length"))
            expected = exact_bytes or total
            resuming = offset > 0
            downloaded = offset
            last_pct = -1.0
            with open(part_path, "ab" if resuming else "wb") as out_fh:
                async for chunk in resp.aiter_bytes():
                    downloaded += len(chunk)
                    if expected and downloaded > expected:
                        break
                    out_fh.write(chunk)
                    pct = round(downloaded / expected * 100.0, 1) if expected else 0.0
                    if pct - last_pct >= 2.0 or downloaded == expected:
                        last_pct = pct
                        yield {
                            "stage": "downloading",
                            "status": "resuming_206" if resuming else "downloading",
                            "completed": downloaded,
                            "total": expected or 0,
                            "pct": min(99.0, pct),
                        }
        if expected and downloaded > expected:
            part_path.unlink(missing_ok=True)
            raise _DownloadError("size_mismatch", f"The server sent more than the {expected} bytes it declared.")
        if expected and downloaded < expected:
            raise _DownloadError(
                "incomplete", f"Only {downloaded} of {expected} bytes arrived: start again to continue from here."
            )
        return
    raise _DownloadError("download_failed", "Too many redirects.")


def _parse_content_range(raw: str | None) -> tuple[int | None, int | None]:
    """Read `bytes 5-9/10` and `bytes */10` as `(start, total)`."""
    match = re.fullmatch(r"bytes (?:(\d+)-\d+|\*)/(\d+|\*)", (raw or "").strip())
    if match is None:
        return None, None
    start, total = match.groups()
    return (int(start) if start else None), (int(total) if total != "*" else None)


def _ollama_label(parts: tuple[str, ...]) -> str:
    """Turn `registry/owner/model/tag` into the name Ollama uses for it."""
    *owner, name, tag = parts if len(parts) >= 2 else ("", *parts)
    if len(owner) >= 2 and owner[0].lower() in ("registry.ollama.ai", "ollama.com"):
        owner = [] if owner[1:] == ["library"] else owner[1:]
    return "/".join((*owner, name)) + f":{tag}"


def discover_local_models(
    *,
    ollama_dir: pathlib.Path | str | None = None,
    hf_cache_dir: pathlib.Path | str | None = None,
    lmstudio_dir: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Read-only Zero-Copy scan of Ollama, HuggingFace Hub, and LM Studio local caches."""
    home = pathlib.Path.home()
    ol_root = pathlib.Path(ollama_dir or os.environ.get("OLLAMA_MODELS") or home / ".ollama" / "models").expanduser()
    hf_home = pathlib.Path(os.environ.get("HF_HOME") or home / ".cache" / "huggingface")
    hf_root = pathlib.Path(hf_cache_dir or os.environ.get("HF_HUB_CACHE") or hf_home / "hub").expanduser()
    lms_root = pathlib.Path(lmstudio_dir or home / ".lmstudio" / "models").expanduser()

    discovered: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    # 1. Ollama manifests (read-only); newer versions keep a second catalogue next to the first
    ollama_models: dict[str, tuple[pathlib.Path, int]] = {}
    for manifests_dir in (ol_root / "manifests", ol_root / "manifests-v2"):
        for mf in sorted(manifests_dir.rglob("*")):
            if not mf.is_file():
                continue
            try:
                layers = json.loads(mf.read_text(encoding="utf-8"))["layers"]
                total_bytes = sum(int(layer["size"]) for layer in layers)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            # A model without weights runs on somebody else's servers.
            if total_bytes > 0:
                ollama_models[_ollama_label(mf.relative_to(manifests_dir).parts)] = (mf, total_bytes)
    for label, (mf, total_bytes) in ollama_models.items():
        size_gb = round(total_bytes / (1024**3), 2)
        discovered.append(
            {
                "source": "ollama",
                "name": label,
                "path": str(mf),
                "size_bytes": total_bytes,
                "size_gb": size_gb,
                "zero_copy": True,
                "extra_disk_gb": 0.0,
                "hardware_fit": evaluate_model_fit(size_gb),
            }
        )

    # 2. HuggingFace Hub GGUF files (read-only)
    if hf_root.is_dir():
        for model_dir in sorted(hf_root.glob("models--*")):
            if not model_dir.is_dir():
                continue
            for gguf in sorted(model_dir.rglob("*.gguf")):
                if not gguf.is_file():
                    continue
                try:
                    sz = gguf.stat().st_size
                    size_gb = round(sz / (1024**3), 2)
                    key = str(gguf.resolve())
                    if key not in seen_paths:
                        seen_paths.add(key)
                        discovered.append(
                            {
                                "source": "huggingface_cache",
                                "name": gguf.name,
                                "path": str(gguf),
                                "size_bytes": sz,
                                "size_gb": size_gb,
                                "zero_copy": True,
                                "extra_disk_gb": 0.0,
                                "hardware_fit": evaluate_model_fit(size_gb),
                            }
                        )
                except OSError:
                    continue

    # 3. LM Studio GGUF files (read-only)
    if lms_root.is_dir():
        for gguf in sorted(lms_root.rglob("*.gguf")):
            if not gguf.is_file():
                continue
            try:
                sz = gguf.stat().st_size
                size_gb = round(sz / (1024**3), 2)
                key = str(gguf.resolve())
                if key not in seen_paths:
                    seen_paths.add(key)
                    discovered.append(
                        {
                            "source": "lmstudio",
                            "name": gguf.name,
                            "path": str(gguf),
                            "size_bytes": sz,
                            "size_gb": size_gb,
                            "zero_copy": True,
                            "extra_disk_gb": 0.0,
                            "hardware_fit": evaluate_model_fit(size_gb),
                        }
                    )
            except OSError:
                continue

    return {
        "ok": True,
        "read_only": True,
        "extra_disk_gb": 0.0,
        "count": len(discovered),
        "models": discovered,
    }
